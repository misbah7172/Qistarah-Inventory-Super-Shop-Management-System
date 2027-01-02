import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import * as React from "react";

import { sortedPositions, type ServerSort } from "@/lib/tableSort";
import { cn } from "@/lib/utils";

interface ScreenSort {
  head: HTMLTableCellElement;
  descending: boolean;
}

interface SortContextValue {
  server: ServerSort | null;
  screen: ScreenSort | null;
  setScreen: (sort: ScreenSort | null) => void;
}

const SortContext = React.createContext<SortContextValue | null>(null);

interface TableProps extends React.HTMLAttributes<HTMLTableElement> {
  /**
   * Click on a column heading to sort. `true`: the rows on the screen are all rows, sort them by
   * the text of the cells (`data-sort` on a cell when its text is not what counts). A
   * `ServerSort`: the list comes in pages, the headings with a `sortKey` ask the server.
   * Rows with `data-detail` stay below the row before them, rows with `data-fixed` at the end.
   */
  sortable?: boolean | ServerSort;
}

export const Table = React.forwardRef<HTMLTableElement, TableProps>(
  ({ className, sortable = false, ...props }, ref) => {
    const [screen, setScreen] = React.useState<ScreenSort | null>(null);
    const server = typeof sortable === "object" ? sortable : null;
    const table = (
      <div className="relative w-full overflow-x-auto">
        <table ref={ref} className={cn("w-full caption-bottom text-sm", className)} {...props} />
      </div>
    );
    // Also without sorting: a table inside a row must not use the sorting of the outer one.
    return (
      <SortContext.Provider value={sortable ? { server, screen, setScreen } : null}>
        {table}
      </SortContext.Provider>
    );
  }
);
Table.displayName = "Table";

export const TableHeader = React.forwardRef<
  HTMLTableSectionElement,
  React.HTMLAttributes<HTMLTableSectionElement>
>(({ className, ...props }, ref) => (
  <thead ref={ref} className={cn("[&_tr]:border-b", className)} {...props} />
));
TableHeader.displayName = "TableHeader";

function cellText(row: HTMLTableRowElement, column: number): string {
  const cell = row.cells[column];
  if (!cell) return "";
  const select = cell.querySelector("select");
  const shown = select ? (select.selectedOptions[0]?.text ?? "") : cell.innerText;
  return cell.dataset.sort ?? shown.trim().split("\n")[0];
}

/** Keys of the rows in the order of the chosen column, or null when they cannot be sorted. */
function sortedKeys(
  body: HTMLTableSectionElement,
  shown: string[],
  original: string[],
  sort: ScreenSort
): string[] | null {
  const all = Array.from(body.rows).filter((row) => row.dataset.detail === undefined);
  if (all.length !== shown.length) return null;
  const rows = new Map(shown.map((key, i) => [key, all[i]]));
  const isFixed = (key: string) => rows.get(key)?.dataset.fixed !== undefined;
  const free = original.filter((key) => !isFixed(key));
  const texts = free.map((key) =>
    cellText(rows.get(key) as HTMLTableRowElement, sort.head.cellIndex)
  );
  return [
    ...sortedPositions(texts, sort.descending).map((i) => free[i]),
    ...original.filter(isFixed),
  ];
}

const keyOf = (node: React.ReactNode, index: number) =>
  React.isValidElement(node) && node.key !== null ? String(node.key) : `#${index}`;

export const TableBody = React.forwardRef<
  HTMLTableSectionElement,
  React.HTMLAttributes<HTMLTableSectionElement>
>(({ className, children, ...props }, ref) => {
  const sort = React.useContext(SortContext)?.screen ?? null;
  const body = React.useRef<HTMLTableSectionElement>(null);
  React.useImperativeHandle(ref, () => body.current as HTMLTableSectionElement);
  const [order, setOrder] = React.useState<string[] | null>(null);

  const rows = React.Children.toArray(children);
  const original = rows.map(keyOf);
  const place = new Map(order?.map((key, i) => [key, i]));
  const positions = rows.map((_, i) => i);
  if (sort && order) {
    const at = (i: number) => place.get(original[i]) ?? order.length + i;
    positions.sort((a, b) => at(a) - at(b));
  }
  const shown = positions.map((i) => original[i]);

  // After every change of the rows: read the cells and put the rows in order before the browser
  // paints. It settles after one step, because the order depends on the cells only.
  // eslint-disable-next-line react-hooks/exhaustive-deps -- must run after every render
  React.useLayoutEffect(() => {
    if (!sort || !body.current) return;
    const next = sortedKeys(body.current, shown, original, sort);
    if (next && next.some((key, i) => key !== shown[i])) setOrder(next);
  });

  return (
    <tbody ref={body} className={cn("[&_tr:last-child]:border-0", className)} {...props}>
      {sort ? positions.map((i) => rows[i]) : children}
    </tbody>
  );
});
TableBody.displayName = "TableBody";

export const TableRow = React.forwardRef<
  HTMLTableRowElement,
  React.HTMLAttributes<HTMLTableRowElement>
>(({ className, ...props }, ref) => (
  <tr
    ref={ref}
    className={cn(
      "border-b transition-colors hover:bg-muted/50 data-[state=selected]:bg-muted",
      className
    )}
    {...props}
  />
));
TableRow.displayName = "TableRow";

interface TableHeadProps extends React.ThHTMLAttributes<HTMLTableCellElement> {
  /** Name of the column for the server; needed when the list comes in pages. */
  sortKey?: string;
}

const NO_SORT = /^actions?$/i;

function isLabel(children: React.ReactNode): boolean {
  const parts = React.Children.toArray(children);
  if (!parts.every((part) => typeof part === "string" || typeof part === "number")) return false;
  const text = parts.join("").trim();
  return text !== "" && !NO_SORT.test(text);
}

export const TableHead = React.forwardRef<HTMLTableCellElement, TableHeadProps>(
  ({ className, sortKey, children, ...props }, ref) => {
    const context = React.useContext(SortContext);
    const head = React.useRef<HTMLTableCellElement>(null);
    React.useImperativeHandle(ref, () => head.current as HTMLTableCellElement);
    // `head.current` is only compared after a click, when it is set.
    const [self, setSelf] = React.useState<HTMLTableCellElement | null>(null);
    const canSort = context?.server ? sortKey !== undefined : context !== null && isLabel(children);

    let direction: "ascending" | "descending" | null = null;
    if (context?.server && sortKey === context.server.by) {
      direction = context.server.descending ? "descending" : "ascending";
    } else if (context?.screen && self !== null && context.screen.head === self) {
      direction = context.screen.descending ? "descending" : "ascending";
    }

    const toggle = () => {
      if (!context || !head.current) return;
      if (context.server) {
        context.server.toggle(sortKey ?? "");
        return;
      }
      setSelf(head.current);
      context.setScreen(
        direction === "descending"
          ? null
          : { head: head.current, descending: direction === "ascending" }
      );
    };
    const Icon =
      direction === null ? ChevronsUpDown : direction === "ascending" ? ArrowUp : ArrowDown;

    return (
      <th
        ref={head}
        aria-sort={canSort ? (direction ?? "none") : undefined}
        className={cn(
          "h-10 px-3 text-left align-middle font-medium text-muted-foreground",
          className
        )}
        {...props}
      >
        {canSort ? (
          <button
            type="button"
            onClick={toggle}
            className={cn(
              "inline-flex items-center gap-1 rounded-sm text-left [text-align:inherit] hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              direction && "text-foreground"
            )}
          >
            {children}
            <Icon
              aria-hidden
              className={cn("h-3.5 w-3.5 shrink-0 print:hidden", !direction && "opacity-40")}
            />
          </button>
        ) : (
          children
        )}
      </th>
    );
  }
);
TableHead.displayName = "TableHead";

export const TableCell = React.forwardRef<
  HTMLTableCellElement,
  React.TdHTMLAttributes<HTMLTableCellElement>
>(({ className, ...props }, ref) => (
  <td ref={ref} className={cn("p-3 align-middle", className)} {...props} />
));
TableCell.displayName = "TableCell";
