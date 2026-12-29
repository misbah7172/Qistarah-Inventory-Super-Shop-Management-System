import { useMutation, useQuery } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { BarcodeSvg, QrCodeSvg, layoutBarcode } from "@/components/common/BarcodeGraphic";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/features/auth/useAuth";
import { apiRequest } from "@/lib/api";
import { ALL_BRANCHES, getActiveBranch } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import { printElementInIframe } from "@/lib/printHtml";
import type { BatchStock, LabelData, PaginatedResponse, SystemSetting } from "@/types/api";

export interface PrintableLabelItem {
  title: string;
  subtitle?: string;
  /** Barcode text. Empty for an item label: its primary barcode, else the SKU. */
  code: string;
  qrValue?: string;
  sku?: string;
  /** Item labels show today's price. */
  itemId?: string;
  /** Pack unit of the label; left out = one base unit. */
  itemUnitId?: string | null;
}

interface LabelPrintDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  labels: PrintableLabelItem[];
  isReprint?: boolean;
}

type LabelMode = "barcode" | "both" | "qr";

interface LabelSize {
  widthMm: number;
  heightMm: number;
  text: string;
  paddingMm: number;
  barsMm: number;
  qrPx: number;
  qrOnlyPx: number;
}

const MM = 96 / 25.4;
const SIZES: Record<string, LabelSize> = {
  "38x25mm": { widthMm: 38, heightMm: 25, text: "text-[7px]", paddingMm: 1, barsMm: 7, qrPx: 40, qrOnlyPx: 48 },
  "40x25mm": { widthMm: 40, heightMm: 25, text: "text-[7px]", paddingMm: 1, barsMm: 7, qrPx: 42, qrOnlyPx: 48 },
  "50x30mm": { widthMm: 50, heightMm: 30, text: "text-[8.5px]", paddingMm: 1.5, barsMm: 9, qrPx: 52, qrOnlyPx: 54 },
  "70x40mm": { widthMm: 70, heightMm: 40, text: "text-[11px]", paddingMm: 2.5, barsMm: 13, qrPx: 70, qrOnlyPx: 72 },
  "100x50mm": { widthMm: 100, heightMm: 50, text: "text-[13px]", paddingMm: 3.5, barsMm: 18, qrPx: 90, qrOnlyPx: 90 },
};
const FALLBACK_SIZE = "50x30mm";
const MAX_LABELS = 500;

const targetKey = (itemId: string | undefined, unitId: string | null | undefined) =>
  `${itemId}|${unitId ?? ""}`;

function copiesOf(text: string | undefined): number {
  return Math.min(MAX_LABELS, Math.max(0, Math.floor(Number(text ?? "1") || 0)));
}

export function LabelPrintDialog({
  open,
  onOpenChange,
  labels,
  isReprint = false,
}: LabelPrintDialogProps) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const sheetRef = useRef<HTMLDivElement | null>(null);
  const isItemLabels = labels.some((l) => l.itemId);
  const [chosenSize, setChosenSize] = useState<string | null>(null);
  const [chosenMode, setChosenMode] = useState<LabelMode | null>(null);
  const [showPrice, setShowPrice] = useState(true);
  const [fullQr, setFullQr] = useState(false);
  const [pageMode, setPageMode] = useState<"sheet" | "thermal">("sheet");
  const [copies, setCopies] = useState<string[]>([]);
  const [batchText, setBatchText] = useState("");
  const [bestBefore, setBestBefore] = useState("");

  useEffect(() => {
    if (open) {
      setCopies([]);
      setShowPrice(true);
      setFullQr(false);
      setBatchText("");
      setBestBefore("");
    }
  }, [open]);

  // Batches can be picked when all labels are for one item; the text can also be typed.
  const itemIds = [...new Set(labels.map((l) => l.itemId ?? ""))];
  const batchItemId = itemIds.length === 1 ? itemIds[0] : "";
  const batchesQuery = useQuery({
    queryKey: ["items", "batches", batchItemId, "all"],
    queryFn: () =>
      apiRequest<PaginatedResponse<BatchStock>>(
        `/inventory/batches?item_id=${batchItemId}&page_size=200`
      ),
    enabled: open && Boolean(batchItemId) && hasPermission("inventory:read"),
  });
  const batches = [
    ...new Map((batchesQuery.data?.items ?? []).map((b) => [b.batch_id, b])).values(),
  ].filter((b) => !b.is_placeholder);
  const batchLine = isItemLabels
    ? [
        batchText.trim() && `Batch ${batchText.trim()}`,
        bestBefore && `Best before ${bestBefore}`,
      ].filter(Boolean)
    : [];

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: () => apiRequest<SystemSetting>("/settings"),
    enabled: open,
  });
  const targets = labels
    .filter((l) => l.itemId)
    .map((l) => ({ item_id: l.itemId, item_unit_id: l.itemUnitId ?? null }));
  const dataQuery = useQuery({
    queryKey: ["barcodes", "labels", targets],
    queryFn: () =>
      apiRequest<LabelData[]>("/barcodes/labels", {
        method: "POST",
        body: JSON.stringify({ items: targets }),
      }),
    enabled: open && targets.length > 0,
    // A price label must not show yesterday's price.
    staleTime: 0,
  });
  const dataByTarget = new Map(
    (dataQuery.data ?? []).map((d) => [targetKey(d.item_id, d.item_unit_id), d])
  );

  const savedSize = settingsQuery.data?.default_label_size ?? "";
  const labelSize = chosenSize ?? (savedSize in SIZES ? savedSize : FALLBACK_SIZE);
  const size = SIZES[labelSize];
  const mode = chosenMode ?? (isItemLabels ? "barcode" : "both");
  const priced = isItemLabels && showPrice;
  const companyName = settingsQuery.data?.company_name ?? "Qistarah Inventory";
  const innerMm = size.widthMm - 2 * size.paddingMm;
  const barsWidthMm = mode === "both" ? innerMm - size.qrPx / MM - 1 : innerMm;

  const rows = labels.map((label, idx) => {
    const data = label.itemId
      ? dataByTarget.get(targetKey(label.itemId, label.itemUnitId))
      : undefined;
    const code = label.code || data?.barcode_value || label.sku || "";
    const layout = mode === "qr" ? null : layoutBarcode(code, barsWidthMm);
    return {
      label,
      data,
      code,
      count: copiesOf(copies[idx]),
      hard: mode !== "qr" && (!layout || layout.tooDense),
    };
  });
  const total = rows.reduce((sum, r) => sum + r.count, 0);
  const printed = total <= MAX_LABELS ? rows.flatMap((r) => Array<typeof r>(r.count).fill(r)) : [];
  const names = (list: typeof rows) =>
    [...new Set(list.map((r) => r.label.sku ?? r.code))].slice(0, 10).join(", ");
  const unpriced = priced ? rows.filter((r) => r.data && r.data.price === null) : [];
  const hard = rows.filter((r) => r.hard && r.code);

  const canLog = isReprint && hasPermission("labels:reprint");
  const logMut = useMutation({
    mutationFn: async () => {
      for (const row of rows.filter((r) => r.count > 0)) {
        await apiRequest("/barcodes/reprint-log", {
          method: "POST",
          body: JSON.stringify({
            barcode_value: row.code,
            label_size: labelSize,
            copies: row.count,
          }),
        });
      }
    },
  });

  const handlePrint = async () => {
    if (canLog) await logMut.mutateAsync().catch(() => undefined);
    printElementInIframe(sheetRef.current, {
      title: `${companyName} Labels (${labelSize})`,
      pageSizeCss: pageMode === "thermal" ? `${size.widthMm}mm ${size.heightMm}mm` : "auto",
      pageMarginMm: pageMode === "thermal" ? 0 : 5,
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto p-5">
        <DialogHeader>
          <DialogTitle>Print Labels ({total})</DialogTitle>
          <DialogDescription>
            Printed in real size. Choose Paper Sheet for A4 or PDF, or Thermal Roll for a label
            printer. Print at 100% scale.
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="space-y-1">
            <Label htmlFor="label_size">Label size</Label>
            <Select
              id="label_size"
              value={labelSize}
              onChange={(e) => setChosenSize(e.target.value)}
            >
              {Object.entries(SIZES).map(([key, s]) => (
                <option key={key} value={key}>
                  {s.widthMm} × {s.heightMm} mm
                </option>
              ))}
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="label_mode">Code</Label>
            <Select
              id="label_mode"
              value={mode}
              onChange={(e) => setChosenMode(e.target.value as LabelMode)}
            >
              <option value="barcode">Barcode</option>
              <option value="both">Barcode + QR</option>
              <option value="qr">QR</option>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="label_paper">Printer paper</Label>
            <Select
              id="label_paper"
              value={pageMode}
              onChange={(e) => setPageMode(e.target.value as "sheet" | "thermal")}
            >
              <option value="sheet">A4 / PDF Sheet</option>
              <option value="thermal">Thermal Roll ({labelSize})</option>
            </Select>
          </div>
        </div>

        <div className="flex flex-wrap gap-4 text-sm">
          {isItemLabels && (
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                className="h-4 w-4 rounded border-input"
                checked={showPrice}
                onChange={(e) => setShowPrice(e.target.checked)}
              />
              Show price
            </label>
          )}
          {/* The full QR text names the supplier: never on a label customers see the price on. */}
          {!priced && mode !== "barcode" && labels.some((l) => l.qrValue) && (
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                className="h-4 w-4 rounded border-input"
                checked={fullQr}
                onChange={(e) => setFullQr(e.target.checked)}
              />
              Item details in the QR (internal use, includes the supplier)
            </label>
          )}
        </div>

        {isItemLabels && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {batches.length > 0 && (
              <div className="space-y-1">
                <Label htmlFor="label_batch_pick">Fill in from a batch</Label>
                <Select
                  id="label_batch_pick"
                  value=""
                  onChange={(e) => {
                    const batch = batches.find((b) => b.batch_id === e.target.value);
                    if (!batch) return;
                    setBatchText(batch.batch_no);
                    setBestBefore(batch.expiry_date ?? "");
                  }}
                >
                  <option value="">Choose...</option>
                  {batches.map((b) => (
                    <option key={b.batch_id} value={b.batch_id}>
                      {b.batch_no}
                      {b.expiry_date ? ` (exp. ${b.expiry_date})` : ""}
                    </option>
                  ))}
                </Select>
              </div>
            )}
            <div className="space-y-1">
              <Label htmlFor="label_batch">Batch (optional)</Label>
              <Input
                id="label_batch"
                maxLength={64}
                value={batchText}
                onChange={(e) => setBatchText(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="label_best_before">Best before (optional)</Label>
              <Input
                id="label_best_before"
                type="date"
                value={bestBefore}
                onChange={(e) => setBestBefore(e.target.value)}
              />
            </div>
          </div>
        )}

        <div className="max-h-40 space-y-1.5 overflow-y-auto">
          {rows.map((row, idx) => (
            <div key={`${row.code}-${idx}`} className="flex items-center justify-between gap-3">
              <span className="min-w-0 truncate text-sm">
                {row.label.title}{" "}
                <span className="font-mono text-xs text-muted-foreground">
                  {row.code}
                  {row.label.itemUnitId && row.data && ` (${row.data.unit_code})`}
                </span>
              </span>
              <Input
                type="number"
                min={0}
                max={MAX_LABELS}
                className="h-8 w-20 shrink-0 text-right"
                aria-label={`Number of labels for ${row.code || row.label.title}`}
                value={copies[idx] ?? "1"}
                onChange={(e) =>
                  setCopies(rows.map((_, i) => (i === idx ? e.target.value : (copies[i] ?? "1"))))
                }
              />
            </div>
          ))}
        </div>

        {total > MAX_LABELS && (
          <Alert variant="destructive">Print at most {MAX_LABELS} labels at once.</Alert>
        )}
        {dataQuery.isError && (
          <Alert variant="destructive">Prices could not be loaded: {dataQuery.error.message}</Alert>
        )}
        {priced && getActiveBranch() === ALL_BRANCHES && (
          <Alert>
            All branches is selected, so the labels show head-office prices. Choose a branch first
            to print its own prices.
          </Alert>
        )}
        {unpriced.length > 0 && (
          <Alert variant="warning">No selling price, so no price is printed: {names(unpriced)}</Alert>
        )}
        {hard.length > 0 && (
          <Alert variant="warning">
            Too long to scan well at this size: {names(hard)}. Use a wider label or a QR.
          </Alert>
        )}

        <div
          ref={sheetRef}
          className="flex max-h-[50vh] flex-wrap gap-3 overflow-y-auto rounded-md border bg-muted/30 p-4"
        >
          {printed.map((row, idx) => {
            const { label, data, code } = row;
            const isPack = Boolean(label.itemUnitId && data);
            const price = priced ? data?.price : null;
            const qr = !priced && fullQr && label.qrValue ? label.qrValue : code;
            return (
              <div
                key={idx}
                style={{
                  width: `${size.widthMm}mm`,
                  height: `${size.heightMm}mm`,
                  padding: `${size.paddingMm}mm`,
                  breakInside: "avoid",
                  pageBreakInside: "avoid",
                }}
                className={`box-border flex shrink-0 flex-col justify-between overflow-hidden bg-white leading-tight text-black ${size.text} ${
                  pageMode === "sheet" ? "rounded border border-black/50" : ""
                }`}
              >
                <div>
                  <div className="truncate text-center font-bold">{companyName}</div>
                  <div className="truncate text-center font-semibold">{label.title}</div>
                  {!label.itemId && label.subtitle && (
                    <div className="truncate text-center">{label.subtitle}</div>
                  )}
                </div>
                <div className="flex items-center justify-center gap-[1mm]">
                  {mode !== "qr" && (
                    <div className="min-w-0">
                      <BarcodeSvg value={code} maxWidthMm={barsWidthMm} heightMm={size.barsMm} />
                      <div className="truncate text-center font-mono">{code}</div>
                    </div>
                  )}
                  {mode !== "barcode" && (
                    <QrCodeSvg value={qr} size={mode === "qr" ? size.qrOnlyPx : size.qrPx} />
                  )}
                </div>
                <div>
                  <div className="flex justify-between gap-1">
                    <span className="truncate font-mono">{label.sku}</span>
                    {isPack && data && (
                      <span className="shrink-0 font-semibold">
                        <span className="capitalize">{data.unit_code}</span> ={" "}
                        {formatNumber(data.unit_factor)} {data.base_unit}
                      </span>
                    )}
                  </div>
                  {batchLine.length > 0 && (
                    <div className="truncate text-center" style={{ fontSize: "0.85em" }}>
                      {batchLine.join(" · ")}
                    </div>
                  )}
                  {price && (
                    <div className="truncate text-center font-bold" style={{ fontSize: "1.35em" }}>
                      {formatCurrency(price, symbol)}{" "}
                      <span style={{ fontSize: "0.7em" }}>
                        {!isPack && data && !data.whole_units_only && `/ ${data.base_unit} `}
                        incl. VAT
                      </span>
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Close
          </Button>
          <Button
            onClick={() => void handlePrint()}
            disabled={
              printed.length === 0 ||
              (priced && !dataQuery.isError && (!dataQuery.data || dataQuery.isFetching)) ||
              logMut.isPending
            }
          >
            <Printer className="h-4 w-4" />
            Print {total === 1 ? "Label" : `${total} Labels`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
