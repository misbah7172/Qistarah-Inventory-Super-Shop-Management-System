import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { A4Paper } from "@/features/prints/A4Paper";
import { paperMoment, paperText } from "@/features/prints/paperText";
import { ReceiptPaper } from "@/features/prints/ReceiptPaper";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { printElementInIframe } from "@/lib/printHtml";
import type { Paper, PaperSize, PrintKind } from "@/types/api";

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

const problem = (error: Error) =>
  error instanceof ApiError
    ? error.message
    : "No connection, nothing was printed. Try again. If the print was counted already, the paper says COPY.";

interface PrintDialogProps {
  kind: PrintKind;
  id: string;
  title: string;
  /** Large above the paper: what the cashier hands over now. */
  handOver?: string;
  closeLabel?: string;
  /** Just sold or taken back: prints by itself when this computer is set so. */
  isNew?: boolean;
  startWith?: PaperSize;
  onClose: () => void;
}

/** Shows a bill or a return as it will be printed, and prints it. The server counts first. */
export function PrintDialog({
  kind,
  id,
  title,
  handOver,
  closeLabel = "Close",
  isNew = false,
  startWith = "receipt",
  onClose,
}: PrintDialogProps) {
  const queryClient = useQueryClient();
  const { symbol } = useCurrency();
  const sheet = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<PaperSize>(startWith);
  const [autoPrint, setAutoPrint] = useAutoPrint();
  const [startsPrinting] = useState(isNew && autoPrint);
  const [printed, setPrinted] = useState<Paper | null>(null);
  const url = `/prints/${kind}/${id}`;

  const print = useMutation<Paper, Error, PaperSize>({
    mutationFn: (paper) =>
      apiRequest<Paper>(url, { method: "POST", body: JSON.stringify({ paper }) }),
    onSuccess: (data, paper) => {
      // The sheet must show what was counted (original or copy) before it is copied for printing.
      flushSync(() => setPrinted(data));
      printElementInIframe(sheet.current, {
        title: data.number,
        pageSizeCss: paper === "a4" ? "A4" : "80mm auto",
        pageMarginMm: paper === "a4" ? 12 : 3,
      });
      queryClient.invalidateQueries({ queryKey: ["prints"] });
    },
  });
  const look = useQuery<Paper, ApiError>({
    queryKey: ["paper", kind, id],
    queryFn: () => apiRequest<Paper>(url),
    enabled: !startsPrinting || print.isError,
    staleTime: 0,
    gcTime: 0,
  });

  const started = useRef(false);
  const { mutate } = print;
  useEffect(() => {
    if (!startsPrinting || started.current) return;
    started.current = true;
    mutate("receipt");
  }, [startsPrinting, mutate]);

  const paper = printed ?? look.data;
  const text = paperText(paper?.language ?? "en");
  const last = paper?.prints[0];
  const next = paper && paper.print_count > 0 ? "a copy" : "";
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        className={`max-h-[92vh] overflow-y-auto ${size === "a4" ? "max-w-4xl" : "max-w-md"}`}
        aria-describedby={undefined}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
        </DialogHeader>
        {handOver && <p className="text-center text-2xl font-semibold">{handOver}</p>}
        <div role="group" aria-label="Paper" className="flex gap-2">
          {(["receipt", "a4"] as const).map((s) => (
            <Button
              key={s}
              size="sm"
              variant={size === s ? "default" : "outline"}
              aria-pressed={size === s}
              disabled={print.isPending}
              onClick={() => setSize(s)}
            >
              {s === "a4" ? "A4 paper" : "Receipt, 80 mm"}
            </Button>
          ))}
        </div>
        {look.isError && !printed && (
          <Alert variant="destructive">{problem(look.error)}</Alert>
        )}
        {print.isError && <Alert variant="destructive">{problem(print.error)}</Alert>}
        {!paper && !look.isError && (
          <p className="py-6 text-center text-sm text-muted-foreground">Loading…</p>
        )}
        {paper && (
          <div className="overflow-x-auto rounded border bg-white p-3">
            <div ref={sheet} className={size === "a4" ? "min-w-[640px]" : ""}>
              {size === "a4" ? (
                <A4Paper paper={paper} text={text} symbol={symbol} />
              ) : (
                <ReceiptPaper paper={paper} text={text} symbol={symbol} />
              )}
            </div>
          </div>
        )}
        {paper && last && (
          <p className="text-sm text-muted-foreground">
            {last.paper === "unknown"
              ? "From before prints were counted, so a new print is a copy."
              : `Printed ${paper.print_count === 1 ? "once" : `${paper.print_count} times`}, last on ${paperMoment(last.printed_at)} by ${last.printed_by}.`}
          </p>
        )}
        {isNew && (
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={autoPrint}
              onChange={(e) => setAutoPrint(e.target.checked)}
            />
            Print every receipt by itself on this computer
          </label>
        )}
        <DialogFooter>
          <Button
            variant="outline"
            disabled={!paper || print.isPending}
            onClick={() => print.mutate(size)}
          >
            <Printer className="mr-2 h-4 w-4" />
            {print.isPending ? "Printing…" : `Print ${next || (size === "a4" ? "A4" : "receipt")}`}
          </Button>
          <Button autoFocus onClick={onClose}>
            {closeLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
