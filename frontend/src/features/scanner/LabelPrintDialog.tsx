import { useMutation, useQuery } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Code128Svg, QrCodeSvg } from "@/components/common/BarcodeGraphic";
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
import { printElementInIframe } from "@/lib/printHtml";
import type { SystemSetting } from "@/types/api";

export interface PrintableLabelItem {
  title: string;
  subtitle?: string;
  code: string;
  qrValue?: string;
  sku?: string;
}

interface LabelPrintDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  labels: PrintableLabelItem[];
  isReprint?: boolean;
  defaultQrContent?: "compact" | "full";
}

interface LabelSizeSpec {
  widthMm: number;
  heightMm: number;
  cardClass: string;
  qrSize: number;
  qrOnlySize: number;
  barcodeHeight: number;
  barcodeWidth: number;
}

const SIZE_SPECS: Record<string, LabelSizeSpec> = {
  "40x25mm": {
    widthMm: 40,
    heightMm: 25,
    cardClass: "w-[40mm] min-h-[25mm] p-[2mm] text-[7.5px] leading-tight",
    qrSize: 48,
    qrOnlySize: 64,
    barcodeHeight: 20,
    barcodeWidth: 0.9,
  },
  "50x30mm": {
    widthMm: 50,
    heightMm: 30,
    cardClass: "w-[50mm] min-h-[30mm] p-[2.2mm] text-[8.5px] leading-tight",
    qrSize: 58,
    qrOnlySize: 78,
    barcodeHeight: 24,
    barcodeWidth: 1.0,
  },
  "70x40mm": {
    widthMm: 70,
    heightMm: 40,
    cardClass: "w-[70mm] min-h-[40mm] p-[3.5mm] text-[10px] leading-snug",
    qrSize: 70,
    qrOnlySize: 104,
    barcodeHeight: 30,
    barcodeWidth: 1.2,
  },
  "100x50mm": {
    widthMm: 100,
    heightMm: 50,
    cardClass: "w-[100mm] min-h-[50mm] p-[4mm] text-[11px] leading-snug",
    qrSize: 84,
    qrOnlySize: 128,
    barcodeHeight: 38,
    barcodeWidth: 1.5,
  },
};

export function LabelPrintDialog({
  open,
  onOpenChange,
  labels,
  isReprint = false,
  defaultQrContent = "compact",
}: LabelPrintDialogProps) {
  const { hasPermission } = useAuth();
  const sheetRef = useRef<HTMLDivElement | null>(null);
  const [labelSize, setLabelSize] = useState("50x30mm");
  const [mode, setMode] = useState<"both" | "code128" | "qr">("both");
  const [qrContent, setQrContent] = useState<"compact" | "full">(defaultQrContent);
  const [pageMode, setPageMode] = useState<"sheet" | "thermal">("sheet");
  const [copies, setCopies] = useState("1");

  useEffect(() => {
    if (open) {
      setCopies("1");
      setQrContent(defaultQrContent);
    }
  }, [open, defaultQrContent]);

  const parsedCopies = Math.min(50, Math.max(1, Math.floor(Number(copies) || 1)));
  const expandedLabels = labels.flatMap((lbl) =>
    Array.from({ length: parsedCopies }, () => lbl)
  );
  const spec = SIZE_SPECS[labelSize] ?? SIZE_SPECS["50x30mm"];

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: () => apiRequest<SystemSetting>("/settings"),
    enabled: open,
  });

  const reprintMut = useMutation({
    mutationFn: async () => {
      if (!isReprint || !hasPermission("labels:reprint")) return;
      for (const lbl of labels) {
        await apiRequest("/barcodes/reprint-log", {
          method: "POST",
          body: JSON.stringify({
            barcode_value: lbl.code,
            label_size: labelSize,
            copies: parsedCopies,
          }),
        });
      }
    },
  });

  const companyName = settingsQuery.data?.company_name ?? "Qistarah Inventory";

  const handlePrint = async () => {
    if (isReprint && hasPermission("labels:reprint")) {
      await reprintMut.mutateAsync().catch(() => undefined);
    }
    printElementInIframe(sheetRef.current, {
      title: `${companyName} Labels (${labelSize})`,
      pageSizeCss:
        pageMode === "thermal" ? `${spec.widthMm}mm ${spec.heightMm}mm` : "auto",
      pageMarginMm: pageMode === "thermal" ? 0 : 5,
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto p-5">
        <DialogHeader>
          <DialogTitle>Print Thermal Labels ({expandedLabels.length})</DialogTitle>
          <DialogDescription>
            Sized in real millimeters ({labelSize}). Choose Paper Sheet for A4/PDF or Thermal Roll for dedicated sticker printers.
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-5">
          <div className="space-y-1">
            <Label>Label Dimensions</Label>
            <Select value={labelSize} onChange={(e) => setLabelSize(e.target.value)}>
              <option value="40x25mm">40 × 25 mm (Mini)</option>
              <option value="50x30mm">50 × 30 mm (Compact)</option>
              <option value="70x40mm">70 × 40 mm (Standard)</option>
              <option value="100x50mm">100 × 50 mm (Wide)</option>
            </Select>
          </div>
          <div className="space-y-1">
            <Label>Barcode Format</Label>
            <Select
              value={mode}
              onChange={(e) => setMode(e.target.value as "both" | "code128" | "qr")}
            >
              <option value="both">Code 128 + QR Code</option>
              <option value="code128">Code 128 Only</option>
              <option value="qr">QR Code Only</option>
            </Select>
          </div>
          <div className="space-y-1">
            <Label>QR Content</Label>
            <Select
              value={qrContent}
              disabled={mode === "code128"}
              onChange={(e) => setQrContent(e.target.value as "compact" | "full")}
            >
              <option value="compact">Short ID (Easy Small Scan)</option>
              <option value="full">Embedded Item Info</option>
            </Select>
          </div>
          <div className="space-y-1">
            <Label>Printer Paper</Label>
            <Select
              value={pageMode}
              onChange={(e) => setPageMode(e.target.value as "sheet" | "thermal")}
            >
              <option value="sheet">A4 / Letter / PDF Sheet</option>
              <option value="thermal">Thermal Roll ({labelSize})</option>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="label_copies">Copies</Label>
            <Input
              id="label_copies"
              type="number"
              min={1}
              max={50}
              value={copies}
              onChange={(e) => setCopies(e.target.value)}
            />
          </div>
        </div>

        <div
          ref={sheetRef}
          className="flex flex-wrap gap-3 rounded-md border bg-muted/30 p-4"
        >
          {expandedLabels.map((lbl, idx) => {
            const resolvedQrValue =
              qrContent === "full" && lbl.qrValue ? lbl.qrValue : lbl.code;
            if (mode === "qr") {
              return (
                <div
                  key={`${lbl.code}-${idx}`}
                  style={{ breakInside: "avoid", pageBreakInside: "avoid" }}
                  className={`box-border flex items-center justify-between gap-2 overflow-hidden rounded border border-black/50 bg-white text-black ${spec.cardClass}`}
                >
                  <div className="flex min-w-0 flex-1 flex-col justify-between self-stretch">
                    <div className="border-b border-black/20 pb-0.5">
                      <div className="truncate font-bold uppercase tracking-wider">
                        {companyName}
                      </div>
                      {lbl.sku && <div className="truncate font-mono">{lbl.sku}</div>}
                    </div>
                    <div className="mt-0.5 line-clamp-2 font-semibold">{lbl.title}</div>
                    {lbl.subtitle && (
                      <div className="truncate text-[7.5px] text-neutral-600">{lbl.subtitle}</div>
                    )}
                    <div className="mt-0.5 truncate font-mono font-semibold">{lbl.code}</div>
                  </div>
                  <div className="shrink-0">
                    <QrCodeSvg value={resolvedQrValue} size={spec.qrOnlySize} />
                  </div>
                </div>
              );
            }

            return (
              <div
                key={`${lbl.code}-${idx}`}
                style={{ breakInside: "avoid", pageBreakInside: "avoid" }}
                className={`box-border overflow-hidden rounded border border-black/50 bg-white text-black ${spec.cardClass}`}
              >
                <div className="flex items-center justify-between gap-1 border-b border-black/20 pb-0.5 font-bold uppercase tracking-wider">
                  <span className="truncate">{companyName}</span>
                  {lbl.sku && <span className="shrink-0 font-mono">{lbl.sku}</span>}
                </div>
                <div className="mt-0.5 truncate font-semibold">{lbl.title}</div>
                {lbl.subtitle && (
                  <div className="truncate text-[7.5px] text-neutral-600">{lbl.subtitle}</div>
                )}
                <div className="mt-1 flex items-center justify-between gap-1.5">
                  <div className="min-w-0 flex-1 overflow-hidden">
                    <Code128Svg
                      value={lbl.code}
                      height={spec.barcodeHeight}
                      width={spec.barcodeWidth}
                    />
                  </div>
                  {mode === "both" && (
                    <div className="shrink-0">
                      <QrCodeSvg value={resolvedQrValue} size={spec.qrSize} />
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
          <Button onClick={() => void handlePrint()} disabled={expandedLabels.length === 0}>
            <Printer className="h-4 w-4" />
            Print Label{expandedLabels.length > 1 ? "s" : ""}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
