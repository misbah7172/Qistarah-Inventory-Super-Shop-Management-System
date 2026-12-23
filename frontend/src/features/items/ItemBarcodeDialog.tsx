import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Printer, QrCode, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";

import { Code128Svg, QrCodeSvg } from "@/components/common/BarcodeGraphic";
import { formatItemType } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/features/auth/useAuth";
import {
  LabelPrintDialog,
  type PrintableLabelItem,
} from "@/features/scanner/LabelPrintDialog";
import { ApiError, apiRequest } from "@/lib/api";
import { buildItemQrPayload } from "@/lib/qrItemParser";
import type { BarcodeRecord, InventoryItem } from "@/types/api";

interface ItemBarcodeDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  item: InventoryItem | null;
}

export function ItemBarcodeDialog({ open, onOpenChange, item }: ItemBarcodeDialogProps) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canWriteBarcodes = hasPermission("barcodes:write");

  const [customValue, setCustomValue] = useState("");
  const [symbology, setSymbology] = useState<"CODE128" | "QR" | "EAN13" | "OTHER">("QR");
  const [qrMode, setQrMode] = useState<"compact" | "full">("compact");
  const [printLabels, setPrintLabels] = useState<PrintableLabelItem[] | null>(null);
  const [createNotice, setCreateNotice] = useState<string | null>(null);

  useEffect(() => {
    setCustomValue("");
    setCreateNotice(null);
  }, [open, item?.id]);

  const barcodesQuery = useQuery({
    queryKey: ["barcodes", { itemId: item?.id }],
    queryFn: () => apiRequest<BarcodeRecord[]>(`/barcodes?item_id=${item!.id}`),
    enabled: open && Boolean(item),
  });

  const makePrintable = (bc: BarcodeRecord): PrintableLabelItem => ({
    title: item!.name,
    subtitle: [formatItemType(item!.item_type), item!.brand, item!.part_number]
      .filter(Boolean)
      .join(" • "),
    code: bc.barcode_value,
    qrValue: bc.qr_payload ?? buildItemQrPayload(item!, bc.barcode_value),
    sku: item!.sku,
  });

  const generateDefaultMut = useMutation<BarcodeRecord, ApiError, boolean>({
    mutationFn: () =>
      apiRequest<BarcodeRecord>(`/barcodes/items/${item!.id}/generate`, {
        method: "POST",
      }),
    onSuccess: (bc, shouldPrint) => {
      queryClient.invalidateQueries({ queryKey: ["barcodes"] });
      if (shouldPrint) {
        setPrintLabels([makePrintable(bc)]);
      }
    },
  });

  const createCustomMut = useMutation<BarcodeRecord, ApiError, boolean>({
    mutationFn: () =>
      apiRequest<BarcodeRecord>("/barcodes", {
        method: "POST",
        body: JSON.stringify({
          barcode_value: customValue.trim(),
          symbology,
          entity_type: "item",
          item_id: item!.id,
        }),
      }),
    onSuccess: (bc, shouldPrint) => {
      setCustomValue("");
      setCreateNotice(
        shouldPrint
          ? null
          : `Barcode '${bc.barcode_value}' created and ready to scan or print.`
      );
      queryClient.invalidateQueries({ queryKey: ["barcodes"] });
      if (shouldPrint) {
        setPrintLabels([makePrintable(bc)]);
      }
    },
  });

  const deleteBarcodeMut = useMutation<void, ApiError, string>({
    mutationFn: (barcodeId) =>
      apiRequest(`/barcodes/${barcodeId}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      setCreateNotice(null);
      queryClient.invalidateQueries({ queryKey: ["barcodes"] });
    },
  });

  const barcodes = barcodesQuery.data ?? [];

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <QrCode className="h-4 w-4" />
              Item Barcodes &amp; Print — {item?.sku}
            </DialogTitle>
            <DialogDescription>
              Create barcodes for <strong>{item?.name}</strong>. Printed QR codes embed full item information (SKU, name, type, brand, part number, and specs) for instant recognition.
            </DialogDescription>
          </DialogHeader>

          {item && (
            <div className="space-y-4">
              {(generateDefaultMut.isError || createCustomMut.isError || deleteBarcodeMut.isError) && (
                <Alert variant="destructive">
                  {generateDefaultMut.error?.message ||
                    createCustomMut.error?.message ||
                    deleteBarcodeMut.error?.message}
                </Alert>
              )}
              {createNotice && <Alert variant="success">{createNotice}</Alert>}

              {canWriteBarcodes && (
                <div className="space-y-3 rounded-md border p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-sm font-medium">Create Custom Item Barcode</div>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={generateDefaultMut.isPending}
                      onClick={() => generateDefaultMut.mutate(true)}
                    >
                      <Printer className="h-3.5 w-3.5" />
                      {barcodes.length === 0
                        ? "Auto Default & Print"
                        : "Print Latest Label"}
                    </Button>
                  </div>

                  <form
                    className="flex flex-wrap items-end gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (customValue.trim().length >= 2 && !createCustomMut.isPending) {
                        createCustomMut.mutate(false);
                      }
                    }}
                  >
                    <div className="min-w-[180px] flex-1 space-y-1">
                      <Label htmlFor="custom_barcode_val" className="text-xs">
                        Barcode Code / ID
                      </Label>
                      <Input
                        id="custom_barcode_val"
                        className="font-mono text-xs"
                        placeholder={`e.g. ABC001 or QST-ITM-${item.sku}-ALT`}
                        value={customValue}
                        onChange={(e) => {
                          setCustomValue(e.target.value);
                          setCreateNotice(null);
                        }}
                      />
                    </div>
                    <div className="w-28 space-y-1">
                      <Label htmlFor="custom_barcode_sym" className="text-xs">
                        Type
                      </Label>
                      <Select
                        id="custom_barcode_sym"
                        className="text-xs"
                        value={symbology}
                        onChange={(e) =>
                          setSymbology(e.target.value as "CODE128" | "QR" | "EAN13" | "OTHER")
                        }
                      >
                        <option value="QR">QR</option>
                        <option value="CODE128">CODE128</option>
                        <option value="EAN13">EAN13</option>
                        <option value="OTHER">OTHER</option>
                      </Select>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Button
                        type="submit"
                        size="sm"
                        disabled={customValue.trim().length < 2 || createCustomMut.isPending}
                      >
                        <Plus className="h-3.5 w-3.5" />
                        Create
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={customValue.trim().length < 2 || createCustomMut.isPending}
                        onClick={() => createCustomMut.mutate(true)}
                      >
                        <Printer className="h-3.5 w-3.5" />
                        Create &amp; Print
                      </Button>
                    </div>
                  </form>
                </div>
              )}

              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm font-medium">
                    Registered Barcodes ({barcodes.length})
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-xs text-muted-foreground">QR Data:</span>
                    <Select
                      className="h-7 w-44 text-xs"
                      value={qrMode}
                      onChange={(e) => setQrMode(e.target.value as "compact" | "full")}
                    >
                      <option value="compact">Short ID (Small &amp; Easy Scan)</option>
                      <option value="full">Embedded Item Info</option>
                    </Select>
                  </div>
                </div>
                {barcodesQuery.isLoading ? (
                  <p className="text-xs text-muted-foreground">Loading barcodes...</p>
                ) : barcodes.length === 0 ? (
                  <p className="rounded-md border border-dashed p-4 text-center text-xs text-muted-foreground">
                    No barcode created yet for this item. Click <strong>Auto Default &amp; Print</strong> above or add a custom barcode.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {barcodes.map((bc) => {
                      const fullQrPayload =
                        bc.qr_payload ?? buildItemQrPayload(item, bc.barcode_value);
                      const displayedQr =
                        qrMode === "compact" ? bc.barcode_value : fullQrPayload;
                      return (
                        <div
                          key={bc.id}
                          className="flex flex-wrap items-center justify-between gap-3 rounded-md border p-3"
                        >
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-mono text-xs font-semibold">
                                {bc.barcode_value}
                              </span>
                              <Badge variant="outline" className="text-[10px]">
                                {bc.symbology}
                              </Badge>
                            </div>
                            <div className="truncate font-mono text-[11px] text-muted-foreground">
                              {qrMode === "compact"
                                ? `Clean QR (${bc.barcode_value})`
                                : `Embedded QR Info: ${fullQrPayload}`}
                            </div>
                          </div>

                          <div className="flex items-center gap-3">
                            <div className="hidden sm:block">
                              <Code128Svg value={bc.barcode_value} height={24} width={1.0} displayValue={false} />
                            </div>
                            <QrCodeSvg value={displayedQr} size={76} />
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => setPrintLabels([makePrintable(bc)])}
                            >
                              <Printer className="h-3.5 w-3.5" />
                              Print
                            </Button>
                            {canWriteBarcodes && (
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive hover:text-destructive"
                                disabled={deleteBarcodeMut.isPending}
                                onClick={() => deleteBarcodeMut.mutate(bc.id)}
                                title="Delete barcode"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      <LabelPrintDialog
        open={Boolean(printLabels)}
        onOpenChange={(o) => !o && setPrintLabels(null)}
        labels={printLabels ?? []}
        defaultQrContent={qrMode}
      />
    </>
  );
}
