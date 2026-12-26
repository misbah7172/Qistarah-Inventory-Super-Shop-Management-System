import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Printer, QrCode, Star, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";

import { BarcodeSvg } from "@/components/common/BarcodeGraphic";
import { formatNumber } from "@/components/common/StockStatusBadge";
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
import { detectSymbology, SYMBOLOGY_LABELS } from "@/lib/scan";
import type { BarcodeKind, BarcodeRecord, InventoryItem } from "@/types/api";

const KIND_LABELS: Record<BarcodeKind, string> = {
  manufacturer: "Manufacturer",
  internal: "Internal",
  legacy: "Old code",
};

interface ItemBarcodeDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  item: InventoryItem | null;
}

export function ItemBarcodeDialog({ open, onOpenChange, item }: ItemBarcodeDialogProps) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canWrite = hasPermission("barcodes:write");

  const [code, setCode] = useState("");
  /** Pack unit the new code is on; "" = the base unit. */
  const [unitId, setUnitId] = useState("");
  const [keepWrongDigit, setKeepWrongDigit] = useState(false);
  const [printLabels, setPrintLabels] = useState<PrintableLabelItem[] | null>(null);

  const barcodesQuery = useQuery({
    queryKey: ["barcodes", { itemId: item?.id }],
    queryFn: () => apiRequest<BarcodeRecord[]>(`/barcodes?item_id=${item!.id}`),
    enabled: open && Boolean(item),
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["barcodes"] });

  const addMut = useMutation<BarcodeRecord, ApiError>({
    mutationFn: () =>
      apiRequest<BarcodeRecord>("/barcodes", {
        method: "POST",
        body: JSON.stringify({
          barcode_value: code.trim(),
          entity_type: "item",
          item_id: item!.id,
          item_unit_id: unitId || null,
          ...(keepWrongDigit ? { kind: "legacy" } : {}),
        }),
      }),
    onSuccess: () => {
      setCode("");
      setKeepWrongDigit(false);
      void refresh();
    },
  });

  const generateMut = useMutation<
    BarcodeRecord,
    ApiError,
    { item_unit_id: string | null; force_new: boolean }
  >({
    mutationFn: (body) =>
      apiRequest<BarcodeRecord>(`/barcodes/items/${item!.id}/generate`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: refresh,
  });

  const primaryMut = useMutation<BarcodeRecord, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<BarcodeRecord>(`/barcodes/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_primary: true }),
      }),
    onSuccess: refresh,
  });

  const deleteMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/barcodes/${id}`, { method: "DELETE" }),
    onSuccess: refresh,
  });

  const mutations = [addMut, generateMut, primaryMut, deleteMut];
  const pending = mutations.some((m) => m.isPending);
  const error = mutations.find((m) => m.isError)?.error;
  /** Shows the message of the last action only. */
  const start = (run: () => void) => {
    addMut.reset();
    generateMut.reset();
    primaryMut.reset();
    deleteMut.reset();
    run();
  };

  const itemId = item?.id;
  const { reset: resetAdd } = addMut;
  const { reset: resetGenerate } = generateMut;
  const { reset: resetPrimary } = primaryMut;
  const { reset: resetDelete } = deleteMut;
  useEffect(() => {
    setCode("");
    setUnitId("");
    setKeepWrongDigit(false);
    resetAdd();
    resetGenerate();
    resetPrimary();
    resetDelete();
  }, [open, itemId, resetAdd, resetGenerate, resetPrimary, resetDelete]);

  const barcodes = barcodesQuery.data ?? [];
  const typed = code.trim();
  const detected = detectSymbology(typed);
  const canAdd = typed.length >= 2 && (!detected.badCheckDigit || keepWrongDigit) && !pending;
  // Switched-off packs are listed only while they still have a code.
  const groups = item
    ? [
        { id: null, name: item.unit_of_measure, isActive: true },
        ...item.units.map((u) => ({
          id: u.id,
          name: `${u.unit_code} (${formatNumber(u.factor_to_base)} ${item.unit_of_measure})`,
          isActive: u.is_active,
        })),
      ]
        .map((g) => ({ ...g, codes: barcodes.filter((b) => b.item_unit_id === g.id) }))
        .filter((g) => g.isActive || g.codes.length > 0)
    : [];

  const labelFor = (bc: BarcodeRecord): PrintableLabelItem => ({
    title: item!.name,
    code: bc.barcode_value,
    qrValue: bc.qr_payload ?? buildItemQrPayload(item!, bc.barcode_value),
    sku: item!.sku,
    itemId: item!.id,
    itemUnitId: bc.item_unit_id,
  });
  const primaries = barcodes.filter((b) => b.is_primary);

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <QrCode className="h-4 w-4" />
              Barcodes: {item?.sku}
            </DialogTitle>
            <DialogDescription>
              {item?.name}. The primary code of each unit is printed on its label; every code can
              be scanned.
            </DialogDescription>
          </DialogHeader>

          {item && (
            <div className="space-y-4">
              {error && <Alert variant="destructive">{error.message}</Alert>}
              {barcodesQuery.isError && (
                <Alert variant="destructive">{barcodesQuery.error.message}</Alert>
              )}

              {canWrite && (
                <form
                  className="space-y-2 rounded-md border p-3"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (canAdd) start(() => addMut.mutate());
                  }}
                >
                  <div className="flex flex-wrap items-end gap-2">
                    <div className="min-w-[180px] flex-1 space-y-1">
                      <Label htmlFor="new_barcode">Scan or type a barcode</Label>
                      <Input
                        id="new_barcode"
                        autoComplete="off"
                        className="font-mono text-xs"
                        maxLength={128}
                        value={code}
                        onChange={(e) => {
                          setCode(e.target.value);
                          setKeepWrongDigit(false);
                        }}
                      />
                    </div>
                    <div className="w-44 space-y-1">
                      <Label htmlFor="new_barcode_unit">It is on a</Label>
                      <Select
                        id="new_barcode_unit"
                        className="text-xs"
                        value={unitId}
                        onChange={(e) => setUnitId(e.target.value)}
                      >
                        {groups
                          .filter((g) => g.isActive)
                          .map((g) => (
                            <option key={g.id ?? ""} value={g.id ?? ""}>
                              {g.name}
                            </option>
                          ))}
                      </Select>
                    </div>
                    <Button type="submit" size="sm" disabled={!canAdd}>
                      <Plus className="h-3.5 w-3.5" />
                      Add
                    </Button>
                  </div>
                  {typed.length >= 2 && !detected.badCheckDigit && (
                    <p className="text-xs text-muted-foreground">
                      Prints as {SYMBOLOGY_LABELS[detected.symbology]}
                    </p>
                  )}
                  {detected.badCheckDigit && (
                    <label className="flex items-center gap-2 text-xs text-destructive">
                      <input
                        type="checkbox"
                        className="h-3.5 w-3.5 rounded border-input"
                        checked={keepWrongDigit}
                        onChange={(e) => setKeepWrongDigit(e.target.checked)}
                      />
                      The last digit does not fit, so this may be a typing error. Add it anyway (old
                      code).
                    </label>
                  )}
                </form>
              )}

              <div className="flex justify-end">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={primaries.length === 0}
                  onClick={() => setPrintLabels(primaries.map(labelFor))}
                >
                  <Printer className="h-3.5 w-3.5" />
                  Print labels
                </Button>
              </div>

              {barcodesQuery.isLoading ? (
                <p className="text-xs text-muted-foreground">Loading barcodes...</p>
              ) : (
                groups.map((group) => (
                  <div key={group.id ?? "base"} className="space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 text-sm font-medium">
                        <span className="capitalize">{group.name}</span>
                        {!group.isActive && <Badge variant="secondary">Switched off</Badge>}
                      </div>
                      {canWrite && group.isActive && (
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={pending}
                          onClick={() =>
                            start(() =>
                              generateMut.mutate({
                                item_unit_id: group.id,
                                force_new: group.codes.length > 0,
                              })
                            )
                          }
                        >
                          <Plus className="h-3.5 w-3.5" />
                          Generate internal code
                        </Button>
                      )}
                    </div>
                    {group.codes.length === 0 && (
                      <p className="rounded-md border border-dashed p-3 text-center text-xs text-muted-foreground">
                        No barcode yet.
                      </p>
                    )}
                    {group.codes.map((bc) => (
                      <div
                        key={bc.id}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-md border p-3"
                      >
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="break-all font-mono text-xs font-semibold">
                            {bc.barcode_value}
                          </div>
                          <div className="flex flex-wrap gap-1">
                            {bc.is_primary && <Badge variant="success">Primary</Badge>}
                            {bc.kind && <Badge variant="secondary">{KIND_LABELS[bc.kind]}</Badge>}
                            <Badge variant="outline">
                              {SYMBOLOGY_LABELS[bc.symbology] ?? bc.symbology}
                            </Badge>
                          </div>
                        </div>
                        <div className="hidden bg-white p-1 sm:block">
                          <BarcodeSvg value={bc.barcode_value} maxWidthMm={38} heightMm={8} />
                        </div>
                        <div className="flex items-center gap-1">
                          {canWrite && !bc.is_primary && (
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={pending}
                              onClick={() => start(() => primaryMut.mutate(bc.id))}
                            >
                              <Star className="h-3.5 w-3.5" />
                              Set primary
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => setPrintLabels([labelFor(bc)])}
                          >
                            <Printer className="h-3.5 w-3.5" />
                            Print
                          </Button>
                          {canWrite && (
                            <Button
                              size="sm"
                              variant="ghost"
                              className="text-destructive hover:text-destructive"
                              disabled={pending}
                              onClick={() => start(() => deleteMut.mutate(bc.id))}
                              title="Delete barcode"
                              aria-label={`Delete barcode ${bc.barcode_value}`}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                ))
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      <LabelPrintDialog
        open={Boolean(printLabels)}
        onOpenChange={(o) => !o && setPrintLabels(null)}
        labels={printLabels ?? []}
      />
    </>
  );
}
