import { useQuery } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { Fragment, useRef, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { batchLabel, countGet, shopTime } from "@/features/stock-counts/countApi";
import { printElementInIframe } from "@/lib/printHtml";
import type { CountSheet, StockCountDetail } from "@/types/api";

/** The sheet people count on. It never shows what the system expects. */
export function CountSheetDialog({
  count,
  onClose,
}: {
  count: StockCountDetail;
  onClose: () => void;
}) {
  const [onlyOpen, setOnlyOpen] = useState(false);
  const [category, setCategory] = useState("");
  const sheetRef = useRef<HTMLDivElement>(null);
  const query = useQuery({
    queryKey: ["stock-counts", count.id, "sheet", onlyOpen],
    queryFn: () => countGet<CountSheet>(count, `/sheet?only_open=${onlyOpen}`),
    gcTime: 0,
  });

  const groups = new Map<string, CountSheet["rows"]>();
  for (const row of query.data?.rows ?? []) {
    const name = row.category_name ?? "No category";
    groups.set(name, [...(groups.get(name) ?? []), row]);
  }
  const shown = [...groups].filter(([name]) => !category || name === category);
  const cell = "border border-neutral-500 px-1.5 py-1 align-top";

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-4xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Print count sheet</DialogTitle>
          <DialogDescription>
            Write down when you start and finish. Both times are needed to type the sheet in.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap gap-3">
          <div className="space-y-1">
            <Label htmlFor="sheet-items">Items</Label>
            <Select
              id="sheet-items"
              value={onlyOpen ? "open" : "all"}
              onChange={(e) => setOnlyOpen(e.target.value === "open")}
            >
              <option value="all">All items on the list</option>
              <option value="open">Only items not counted yet</option>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="sheet-category">Category</Label>
            <Select
              id="sheet-category"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
            >
              <option value="">All</option>
              {[...groups.keys()].map((name) => (
                <option key={name}>{name}</option>
              ))}
            </Select>
          </div>
        </div>
        {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
        {query.isLoading && <p className="text-sm text-muted-foreground">Loading...</p>}

        <div className="max-h-[50vh] overflow-auto rounded-md border">
          <div ref={sheetRef}>
            <div className="w-full bg-white p-4 text-xs text-black">
              <div className="mb-3 flex justify-between gap-4">
                <div>
                  <div className="text-base font-bold">Stock take {count.number}</div>
                  <div>
                    {count.branch_code} / {count.location_code} — {count.location_name}
                  </div>
                  <div>Printed {shopTime(new Date().toISOString())}</div>
                </div>
                <div className="space-y-3 text-right">
                  <div>Date: ____________________</div>
                  <div>Counting started: ________ : ________</div>
                  <div>Counting finished: ________ : ________</div>
                </div>
              </div>
              <table className="w-full border-collapse">
                <thead>
                  <tr>
                    {["Code", "Product", "Batch / expiry", "Unit", "Counted", "Note"].map((h) => (
                      <th key={h} className={`${cell} text-left`}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {shown.map(([name, rows]) => (
                    <Fragment key={name}>
                      <tr>
                        <td colSpan={6} className={`${cell} bg-neutral-100 font-semibold`}>
                          {name}
                        </td>
                      </tr>
                      {rows.flatMap((row) =>
                        // One line per batch, and an empty one for a batch that is not known yet.
                        [...(row.tracks_batches ? [...row.batches, null] : [undefined])].map(
                          (batch, i) => (
                            <tr key={`${row.sku}/${i}`} className="break-inside-avoid">
                              <td className={`${cell} font-mono`}>{row.sku}</td>
                              <td className={cell}>
                                {row.name}
                                {row.name_bn && <div>{row.name_bn}</div>}
                              </td>
                              <td className={cell}>
                                {batch ? batchLabel(batch) : batch === null ? "Other:" : ""}
                              </td>
                              <td className={cell}>{row.unit_of_measure}</td>
                              <td className={`${cell} w-24`} />
                              <td className={`${cell} w-28`} />
                            </tr>
                          )
                        )
                      )}
                    </Fragment>
                  ))}
                </tbody>
              </table>
              <div className="mt-8 flex justify-between">
                <div>Counted by: ______________________________</div>
                <div>Signature: ______________________________</div>
              </div>
            </div>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Close
          </Button>
          <Button
            disabled={shown.length === 0}
            onClick={() =>
              printElementInIframe(sheetRef.current, {
                title: count.number,
                pageSizeCss: "A4",
                pageMarginMm: 10,
              })
            }
          >
            <Printer className="h-4 w-4" />
            Print
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
