import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownToLine,
  ExternalLink,
  GitBranch,
  Link2,
  Pencil,
  Plus,
  Printer,
  QrCode,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { BomTreeBranch } from "@/components/common/BomTreeBranch";
import { SpecValue } from "@/components/SpecValue";
import {
  formatCurrency,
  formatItemType,
  formatNumber,
  StockStatusBadge,
} from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import { useAuth } from "@/features/auth/useAuth";
import { COSTS_PERMISSION } from "@/lib/costs";
import { ItemBarcodeDialog } from "@/features/items/ItemBarcodeDialog";
import { ItemFormModal } from "@/features/items/ItemFormModal";
import {
  StockActionModal,
  type StockActionMode,
} from "@/features/items/StockActionModal";
import { CameraScannerView } from "@/features/scanner/CameraScannerView";
import { extractSafeHref, formatSpecLabel } from "@/lib/specUtils";
import {
  LabelPrintDialog,
  type PrintableLabelItem,
} from "@/features/scanner/LabelPrintDialog";
import { apiRequest } from "@/lib/api";
import { useCanReceive } from "@/lib/batches";
import { scannedQuantity, scanText, useScan } from "@/lib/scan";
import { useCurrency } from "@/lib/currency";
import {
  buildItemQrPayload,
  parseQrItemPayload,
  type QrItemPrefill,
} from "@/lib/qrItemParser";
import {
  formatSerialStatus,
  serialDetailUrl,
  serialStatusVariant,
} from "@/lib/serialUtils";
import type {
  Balance,
  BarcodeResolveResponse,
  BomHeader,
  BomTreeNode,
  FactoryCompositionLine,
  GenealogyChildNode,
  ItemWithStock,
  PaginatedResponse,
} from "@/types/api";

function SerialChildBranch({
  node,
  depth = 0,
}: {
  node: GenealogyChildNode;
  depth?: number;
}) {
  return (
    <div className={depth > 0 ? "ml-5 border-l pl-3 pt-1.5" : "pt-1"}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Link
          to={`/inventory/${node.item_id}`}
          className="font-mono text-xs font-semibold text-primary hover:underline"
        >
          {node.sku}
        </Link>
        <span>{node.name}</span>
        <Badge variant="outline">{formatItemType(node.item_type)}</Badge>
        <Badge variant="secondary" className="font-mono">
          Qty: {formatNumber(node.quantity)}
        </Badge>
        {node.serial_number && (
          <Link to={serialDetailUrl(node.serial_number)}>
            <Badge variant="default" className="font-mono">
              {node.serial_number}
            </Badge>
          </Link>
        )}
      </div>
      {node.children.map((child, idx) => (
        <SerialChildBranch key={`${node.item_id}-${idx}`} node={child} depth={depth + 1} />
      ))}
    </div>
  );
}

export function ScannerPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const scanInputRef = useRef<HTMLInputElement | null>(null);

  const [result, setResult] = useState<BarcodeResolveResponse | null>(null);
  const [scanSuccess, setScanSuccess] = useState<string | null>(null);

  const [cameraActive, setCameraActive] = useState(false);

  const [itemModalOpen, setItemModalOpen] = useState(false);
  const [editingItem, setEditingItem] = useState<ItemWithStock | null>(null);
  const [qrPrefill, setQrPrefill] = useState<QrItemPrefill | null>(null);
  const [barcodeDialogItem, setBarcodeDialogItem] = useState<ItemWithStock | null>(null);

  const [linkItemId, setLinkItemId] = useState("");
  const [printLabels, setPrintLabels] = useState<PrintableLabelItem[] | null>(null);
  const [stockModal, setStockModal] = useState<{
    open: boolean;
    mode: StockActionMode;
    item: ItemWithStock | null;
  }>({ open: false, mode: "receive", item: null });

  const matchedItemId =
    result?.status === "matched" && result.item ? result.item.id : null;

  const itemDetailQuery = useQuery({
    queryKey: ["item", matchedItemId],
    queryFn: () => apiRequest<ItemWithStock>(`/items/${matchedItemId}`),
    enabled: Boolean(matchedItemId),
  });

  const activeItem = itemDetailQuery.data ?? result?.item ?? null;
  // Without items:read a scan gives only name, SKU, unit and price.
  const hasDetails = activeItem?.stock_status !== undefined;
  const scanned = result?.status === "matched" && result.item ? scannedQuantity(result) : null;
  const scannedUnitId = scanned?.unit
    ? (activeItem?.units.find((u) => u.unit_code === scanned.unit?.unit_code)?.id ?? null)
    : null;

  const balancesQuery = useQuery({
    queryKey: ["balances", "scanner", matchedItemId],
    queryFn: () => apiRequest<Balance[]>(`/inventory/balances?item_id=${matchedItemId}`),
    enabled: Boolean(matchedItemId),
  });

  const canReadBoms = hasPermission("boms:read");
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const isServiceItem = activeItem?.item_type === "service";
  const supportsBom = Boolean(
    activeItem && !["goods", "component", "service"].includes(activeItem.item_type)
  );

  const activeBomsQuery = useQuery({
    queryKey: ["boms", "scanner", matchedItemId],
    queryFn: () =>
      apiRequest<BomHeader[]>(
        `/boms?output_item_id=${matchedItemId}&active_only=true`
      ),
    enabled: Boolean(matchedItemId && supportsBom && canReadBoms),
  });

  const activeBom = activeBomsQuery.data?.[0] ?? null;

  const bomTreeQuery = useQuery({
    queryKey: ["bom-tree", "scanner", activeBom?.id],
    queryFn: () => apiRequest<BomTreeNode>(`/boms/${activeBom!.id}/tree`),
    enabled: Boolean(activeBom?.id && canReadBoms),
  });

  const factoryCompQuery = useQuery({
    queryKey: ["factory-comp", "scanner", matchedItemId],
    queryFn: () =>
      apiRequest<FactoryCompositionLine[]>(`/boms/factory-composition/${matchedItemId}`),
    enabled: Boolean(
      matchedItemId && activeItem?.item_type === "factory_module" && canReadBoms
    ),
  });

  const itemsForLinkingQuery = useQuery({
    queryKey: ["items", "for-barcode-link"],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
    enabled: result?.status === "unknown" && hasPermission("barcodes:write"),
  });

  const canWriteItems = hasPermission("items:write");
  const canWriteBarcodes = hasPermission("barcodes:write");
  const canReceive = useCanReceive();
  const canReprint = hasPermission("labels:reprint");

  // Codes looked up again after a save: these must not open the item form.
  const quietCodes = useRef(new Set<string>());
  const scan = useScan({
    onScan: (res, code) => {
      setResult(res);
      const quiet = quietCodes.current.delete(code);
      if (!quiet) setScanSuccess(null);
      if (quiet || res.status !== "unknown" || !canWriteItems) {
        setTimeout(() => scanInputRef.current?.focus(), 50);
        return;
      }
      setEditingItem(null);
      setQrPrefill(parseQrItemPayload(code));
      setItemModalOpen(true);
    },
  });
  const { submit: submitScan, setValue: setScanInput } = scan;

  const lookUpQuietly = (code: string) => {
    quietCodes.current.add(code.trim());
    submitScan(code);
  };

  const linkBarcodeMut = useMutation<unknown, Error>({
    mutationFn: () =>
      apiRequest("/barcodes", {
        method: "POST",
        body: JSON.stringify({
          barcode_value: result?.barcode_value,
          entity_type: "item",
          item_id: linkItemId,
        }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["barcodes"] });
      if (result?.barcode_value) {
        lookUpQuietly(result.barcode_value);
      }
    },
  });

  useEffect(() => {
    scanInputRef.current?.focus();
  }, []);

  // Capture USB/Bluetooth keyboard-wedge scans even if focus drifted onto the page body
  useEffect(() => {
    let wedgeBuffer = "";
    let lastKeyAt = 0;

    const onKeyDown = (e: KeyboardEvent) => {
      if (itemModalOpen || stockModal.open || Boolean(printLabels) || Boolean(barcodeDialogItem)) {
        wedgeBuffer = "";
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      const activeEl = document.activeElement;
      if (activeEl === scanInputRef.current) return;
      if (
        activeEl instanceof HTMLInputElement ||
        activeEl instanceof HTMLTextAreaElement ||
        activeEl instanceof HTMLSelectElement ||
        (activeEl instanceof HTMLElement && activeEl.isContentEditable)
      ) {
        return;
      }

      const now = Date.now();
      if (now - lastKeyAt > 500) {
        wedgeBuffer = "";
      }
      lastKeyAt = now;

      if (e.key === "Enter") {
        if (wedgeBuffer.trim().length >= 2) {
          e.preventDefault();
          const captured = wedgeBuffer;
          wedgeBuffer = "";
          submitScan(captured);
        } else {
          wedgeBuffer = "";
        }
        return;
      }

      if (e.key.length === 1) {
        wedgeBuffer += e.key;
        setScanInput(wedgeBuffer);
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [itemModalOpen, stockModal.open, printLabels, barcodeDialogItem, submitScan, setScanInput]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Quick Scan &amp; Lookup</h1>
        </div>
        <Badge variant="success">Scanner Ready</Badge>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <QrCode className="h-4 w-4" />
            Scan or Enter Barcode
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <ScanBox
              scan={scan}
              inputRef={scanInputRef}
              label="Scan a barcode, SKU, serial number or shipment code"
              buttonText="Lookup"
            />
          </div>

          <CameraScannerView
            active={cameraActive}
            onActiveChange={setCameraActive}
            onDecode={submitScan}
          />

          <ScanNotice scan={scan} />
          {result?.status === "invalid" && (
            <Alert variant="destructive">
              {result.message ?? `${result.barcode_value} cannot be used`}
            </Alert>
          )}
          {scanSuccess && <Alert variant="success">{scanSuccess}</Alert>}
        </CardContent>
      </Card>

      {result && result.status === "unknown" && (
        <Card>
          <CardHeader>
            <CardTitle className="break-all">
              Unknown QR / Barcode: {result.barcode_value}
            </CardTitle>
            <CardDescription className="space-y-1">
              <span>
                This code is not yet in inventory. Add it as a new item with pre-filled details,
                or link it to an existing item.
              </span>
              {(() => {
                const scannedHref = extractSafeHref(result.barcode_value);
                if (!scannedHref) return null;
                return (
                  <span className="block pt-1">
                    <a
                      href={scannedHref}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
                    >
                      Open scanned URL
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  </span>
                );
              })()}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {canWriteItems && (
              <div>
                <Button
                  type="button"
                  onClick={() => {
                    setEditingItem(null);
                    setQrPrefill(parseQrItemPayload(result.barcode_value));
                    setItemModalOpen(true);
                  }}
                >
                  <Plus className="h-4 w-4" />
                  Open Editable Popup to Add Item
                </Button>
              </div>
            )}

            {linkBarcodeMut.isError && (
              <Alert variant="destructive">{linkBarcodeMut.error.message}</Alert>
            )}
            {canWriteBarcodes ? (
              <div className="space-y-3">
                <Label>Link to an Existing Inventory Item</Label>
                <div className="flex flex-wrap gap-2">
                  <Select
                    className="max-w-md"
                    value={linkItemId}
                    onChange={(e) => setLinkItemId(e.target.value)}
                  >
                    <option value="">Select item...</option>
                    {(itemsForLinkingQuery.data?.items ?? []).map((it) => (
                      <option key={it.id} value={it.id}>
                        {it.sku} — {it.name}
                      </option>
                    ))}
                  </Select>
                  <Button
                    disabled={!linkItemId || linkBarcodeMut.isPending}
                    onClick={() => linkBarcodeMut.mutate()}
                  >
                    <Link2 className="h-4 w-4" />
                    Link Barcode
                  </Button>
                </div>
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">
                Contact an Inventory Manager or Admin to register unknown barcodes.
              </p>
            )}
          </CardContent>
        </Card>
      )}

      {result && result.status === "matched" && result.entity_type === "item" && activeItem && (
        <Card>
          <CardHeader>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle>{activeItem.name}</CardTitle>
                <CardDescription className="font-mono">
                  SKU: {activeItem.sku} • Barcode: {result.barcode_value}
                </CardDescription>
                {scanned && (scanned.unit || result.source === "scale") && (
                  <p className="mt-1 text-sm">
                    This scan: {scanText(scanned, activeItem)}
                    {result.label_total &&
                      `, label price ${formatCurrency(result.label_total, symbol)}`}
                  </p>
                )}
                {result.message && (
                  <p className="mt-1 text-sm text-destructive">{result.message}</p>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Badge variant="outline">{formatItemType(activeItem.item_type)}</Badge>
                {activeItem.is_recurring && (
                  <Badge variant="secondary" className="font-mono">
                    Recurring • {activeItem.billing_period_months ?? 12} mo
                  </Badge>
                )}
                {hasDetails && <StockStatusBadge status={activeItem.stock_status} />}
              </div>
            </div>
          </CardHeader>
          <CardContent className="space-y-5">
            {isServiceItem ? (
              <div className="grid grid-cols-2 gap-3 rounded-md border bg-muted/30 p-3 sm:grid-cols-4">
                <div>
                  <div className="text-[11px] text-muted-foreground">Fulfillment</div>
                  <div className="font-mono text-base font-semibold">
                    {activeItem.is_recurring
                      ? `Every ${activeItem.billing_period_months ?? 12} mo`
                      : "One-Time Service"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-muted-foreground">Billing Unit</div>
                  <div className="font-mono text-base font-medium">
                    {activeItem.unit_of_measure}
                  </div>
                </div>
                {canSeeCosts && (
                  <div>
                    <div className="text-[11px] text-muted-foreground">Service Cost</div>
                    <div className="font-mono text-base font-medium">
                      {formatCurrency(activeItem.unit_cost, symbol)}
                    </div>
                  </div>
                )}
                <div>
                  <div className="text-[11px] text-muted-foreground">Selling Price</div>
                  <div className="font-mono text-base font-medium">
                    {activeItem.selling_price
                      ? formatCurrency(activeItem.selling_price, symbol)
                      : "—"}
                  </div>
                </div>
              </div>
            ) : hasDetails && (
              <div className="grid grid-cols-2 gap-3 rounded-md border bg-muted/30 p-3 sm:grid-cols-5">
                <div>
                  <div className="text-[11px] text-muted-foreground">Available Loose</div>
                  <div className="font-mono text-base font-semibold">
                    {formatNumber(activeItem.total_available)} {activeItem.unit_of_measure}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-muted-foreground">On Hand</div>
                  <div className="font-mono text-base font-medium">
                    {formatNumber(activeItem.total_on_hand)}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-muted-foreground">Reserved</div>
                  <div className="font-mono text-base font-medium">
                    {formatNumber(activeItem.total_reserved)}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-muted-foreground">Quarantined</div>
                  <div className="font-mono text-base font-medium">
                    {formatNumber(activeItem.total_quarantined)}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-muted-foreground">Min Threshold</div>
                  <div className="font-mono text-base font-medium">
                    {formatNumber(activeItem.min_stock_threshold)}
                  </div>
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2 lg:grid-cols-3">
              <div>
                <span className="text-muted-foreground">Category: </span>
                <span>{activeItem.category_name ?? "—"}</span>
              </div>
              <div>
                <span className="text-muted-foreground">Brand: </span>
                <span>{activeItem.brand ?? "—"}</span>
              </div>
              <div>
                <span className="text-muted-foreground">Supplier: </span>
                <span>{activeItem.supplier ?? "—"}</span>
              </div>
              <div>
                <span className="text-muted-foreground">Part Number: </span>
                <span className="font-mono">{activeItem.part_number ?? "—"}</span>
              </div>
              <div>
                <span className="text-muted-foreground">Serialized: </span>
                <span>{activeItem.is_serialized ? "Yes" : "No (Quantity)"}</span>
              </div>
              {Object.entries(activeItem.attributes ?? {}).map(([k, v]) => (
                <div key={k} className="flex flex-wrap items-baseline gap-1">
                  <span className="text-muted-foreground">{formatSpecLabel(k)}:</span>
                  <SpecValue specKey={k} value={v} />
                </div>
              ))}
            </div>

            {(activeItem.description || activeItem.notes) && (
              <div className="space-y-1 rounded-md border p-3 text-sm">
                {activeItem.description && (
                  <div>
                    <span className="font-medium text-muted-foreground">Description: </span>
                    <span>{activeItem.description}</span>
                  </div>
                )}
                {activeItem.notes && (
                  <div>
                    <span className="font-medium text-muted-foreground">Notes: </span>
                    <span>{activeItem.notes}</span>
                  </div>
                )}
              </div>
            )}

            {(balancesQuery.data ?? []).length > 0 && (
              <div className="overflow-hidden rounded-md border">
                <Table sortable>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Location</TableHead>
                      <TableHead className="text-right">On Hand</TableHead>
                      <TableHead className="text-right">Reserved</TableHead>
                      <TableHead className="text-right">Available</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {balancesQuery.data?.map((b) => (
                      <TableRow key={b.location_id}>
                        <TableCell className="text-xs">
                          <span className="font-mono font-medium">{b.location_code}</span> —{" "}
                          {b.location_name}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {formatNumber(b.quantity_on_hand)}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {formatNumber(b.quantity_reserved)}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs font-semibold">
                          {formatNumber(b.quantity_available)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}

            {supportsBom && canReadBoms && activeBom && (
              <div className="space-y-3 rounded-md border p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-sm font-semibold">
                    <GitBranch className="h-4 w-4 text-primary" />
                    <span>Bill of Materials (BOM v{activeBom.version})</span>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge variant="outline" className="font-mono text-xs">
                      Est. Unit Cost: {formatCurrency(activeBom.estimated_unit_cost, symbol)}
                    </Badge>
                    <Link to="/boms">
                      <Button variant="ghost" size="sm" className="h-7 text-xs">
                        Manage BOMs
                      </Button>
                    </Link>
                  </div>
                </div>
                {activeBom.notes && (
                  <p className="text-xs text-muted-foreground">{activeBom.notes}</p>
                )}
                <div className="overflow-hidden rounded-md border">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>SKU</TableHead>
                        <TableHead>Component / Module</TableHead>
                        <TableHead>Type</TableHead>
                        <TableHead className="text-right">Qty / Unit</TableHead>
                        <TableHead className="text-right">Line Cost</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {activeBom.lines.map((line) => (
                        <TableRow key={line.id}>
                          <TableCell className="font-mono text-xs font-medium">
                            <Link
                              to={`/inventory/${line.child_item_id}`}
                              className="text-primary hover:underline"
                            >
                              {line.child_sku}
                            </Link>
                          </TableCell>
                          <TableCell className="text-xs">{line.child_name}</TableCell>
                          <TableCell>
                            <Badge variant="outline" className="text-[10px]">
                              {formatItemType(line.child_item_type)}
                            </Badge>
                          </TableCell>
                          <TableCell className="text-right font-mono text-xs">
                            {formatNumber(line.quantity_per_unit)} {line.child_unit_of_measure}
                          </TableCell>
                          <TableCell className="text-right font-mono text-xs">
                            {formatCurrency(line.line_cost, symbol)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
                {bomTreeQuery.data && bomTreeQuery.data.children.some((c) => c.children.length > 0) && (
                  <div className="rounded-md bg-muted/30 p-3">
                    <div className="mb-1 text-xs font-medium text-muted-foreground">
                      Nested Sub-Assembly Breakdown (per 1 {activeItem.unit_of_measure})
                    </div>
                    <BomTreeBranch node={bomTreeQuery.data} symbol={symbol} />
                  </div>
                )}
              </div>
            )}

            {activeItem.item_type === "factory_module" &&
              canReadBoms &&
              (factoryCompQuery.data ?? []).length > 0 && (
                <div className="space-y-2 rounded-md border p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 text-sm font-semibold">
                      <GitBranch className="h-4 w-4 text-primary" />
                      <span>Internal Component Composition (Informational)</span>
                    </div>
                    <Badge variant="warning">Factory Pre-Installed</Badge>
                  </div>
                  <div className="overflow-hidden rounded-md border">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>SKU</TableHead>
                          <TableHead>Component</TableHead>
                          <TableHead className="text-right">Qty / Module</TableHead>
                          <TableHead>Notes</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {factoryCompQuery.data?.map((fc) => (
                          <TableRow key={fc.id}>
                            <TableCell className="font-mono text-xs font-medium">
                              <Link
                                to={`/inventory/${fc.component_item_id}`}
                                className="text-primary hover:underline"
                              >
                                {fc.component_sku}
                              </Link>
                            </TableCell>
                            <TableCell className="text-xs">{fc.component_name}</TableCell>
                            <TableCell className="text-right font-mono text-xs">
                              {formatNumber(fc.quantity_per_module)} {fc.component_unit_of_measure}
                            </TableCell>
                            <TableCell className="text-xs text-muted-foreground">
                              {fc.notes ?? "—"}
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                </div>
              )}

            {supportsBom &&
              canReadBoms &&
              !activeBomsQuery.isLoading &&
              !activeBom &&
              (activeItem.item_type !== "factory_module" ||
                (!factoryCompQuery.isLoading && (factoryCompQuery.data ?? []).length === 0)) && (
                <div className="flex items-center justify-between rounded-md border border-dashed px-3 py-2 text-xs text-muted-foreground">
                  <span>
                    No active BOM or composition recipe defined yet for this{" "}
                    {formatItemType(activeItem.item_type).toLowerCase()}.
                  </span>
                  <Link to="/boms" className="font-medium text-primary hover:underline">
                    Define BOM
                  </Link>
                </div>
              )}

            <div className="flex flex-wrap gap-2">
              <Link to={`/inventory/${activeItem.id}`}>
                <Button variant="outline" size="sm">
                  View Full Details
                </Button>
              </Link>
              {canWriteItems && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setEditingItem(activeItem);
                    setQrPrefill(null);
                    setItemModalOpen(true);
                  }}
                >
                  <Pencil className="h-3.5 w-3.5" />
                  Edit Info
                </Button>
              )}
              {!isServiceItem && canReceive(activeItem) && (
                <Button
                  size="sm"
                  onClick={() =>
                    setStockModal({ open: true, mode: "receive", item: activeItem })
                  }
                >
                  <ArrowDownToLine className="h-3.5 w-3.5" />
                  Receive Stock
                </Button>
              )}
              <Button
                variant="outline"
                size="sm"
                onClick={() => setBarcodeDialogItem(activeItem)}
              >
                <QrCode className="h-3.5 w-3.5" />
                Barcodes &amp; Print
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  setPrintLabels([
                    {
                      title: activeItem.name,
                      subtitle: [
                        formatItemType(activeItem.item_type),
                        activeItem.brand,
                        activeItem.part_number,
                      ]
                        .filter(Boolean)
                        .join(" • "),
                      // A scale label is one weighed pack: print the code of the item instead.
                      code: result.source === "scale" ? "" : result.barcode_value,
                      itemId: activeItem.id,
                      itemUnitId: scannedUnitId,
                      qrValue: buildItemQrPayload(activeItem, result.barcode_value),
                      sku: activeItem.sku,
                    },
                  ])
                }
              >
                <Printer className="h-3.5 w-3.5" />
                Print Label
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {result &&
        result.status === "matched" &&
        result.entity_type === "serial_unit" &&
        result.serial && (
          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <CardTitle className="font-mono">{result.serial.serial_number}</CardTitle>
                  <CardDescription>
                    {result.serial.item_name} ({result.serial.item_sku})
                  </CardDescription>
                </div>
                <div className="flex gap-2">
                  <Badge variant="outline">{formatItemType(result.serial.item_type)}</Badge>
                  <Badge variant={serialStatusVariant(result.serial.status)}>
                    {formatSerialStatus(result.serial.status)}
                  </Badge>
                </div>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              {result.serial.parent_serial_number && (
                <Alert variant="success">
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <span className="font-semibold">Attached Inside:</span>
                    <Link
                      to={serialDetailUrl(result.serial.parent_serial_number)}
                      className="font-mono font-semibold underline"
                    >
                      {result.serial.parent_serial_number}
                    </Link>
                    {result.serial.parent_item_name && (
                      <span>({result.serial.parent_item_name})</span>
                    )}
                    {result.serial.root_machine_serial &&
                      result.serial.root_machine_serial !== result.serial.parent_serial_number && (
                        <>
                          <span>→ Machine:</span>
                          <Link
                            to={serialDetailUrl(result.serial.root_machine_serial)}
                            className="font-mono font-semibold underline"
                          >
                            {result.serial.root_machine_serial}
                          </Link>
                        </>
                      )}
                  </div>
                </Alert>
              )}

              <div className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-3">
                <div>
                  <span className="text-muted-foreground">Batch: </span>
                  <span className="font-mono">{result.serial.batch_code ?? "Received"}</span>
                </div>
                <div>
                  <span className="text-muted-foreground">Location: </span>
                  <span className="font-mono">
                    {result.serial.location_code ?? "Attached / External"}
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground">Child Parts: </span>
                  <span>{result.serial.child_tree.length}</span>
                </div>
              </div>

              {result.serial.child_tree.length > 0 && (
                <div className="rounded-md border p-3">
                  <div className="mb-1 flex items-center gap-2 text-sm font-semibold">
                    <GitBranch className="h-4 w-4 text-primary" />
                    <span>Assembled Components &amp; Sub-Modules</span>
                  </div>
                  {result.serial.child_tree.map((child, idx) => (
                    <SerialChildBranch key={`${child.item_id}-${idx}`} node={child} />
                  ))}
                </div>
              )}

              {activeBom && canReadBoms && (
                <div className="rounded-md border p-3">
                  <div className="mb-2 flex items-center justify-between gap-2 text-sm font-semibold">
                    <span className="flex items-center gap-2">
                      <GitBranch className="h-4 w-4 text-primary" />
                      Reference BOM (v{activeBom.version})
                    </span>
                    <Badge variant="outline" className="font-mono text-xs">
                      Est. Unit Cost: {formatCurrency(activeBom.estimated_unit_cost, symbol)}
                    </Badge>
                  </div>
                  <div className="space-y-1 text-xs">
                    {activeBom.lines.map((line) => (
                      <div key={line.id} className="flex items-center justify-between gap-2">
                        <span>
                          <Link
                            to={`/inventory/${line.child_item_id}`}
                            className="font-mono font-medium text-primary hover:underline"
                          >
                            {line.child_sku}
                          </Link>{" "}
                          — {line.child_name}
                        </span>
                        <span className="font-mono">
                          {formatNumber(line.quantity_per_unit)} {line.child_unit_of_measure}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="flex flex-wrap gap-2">
                <Link to={serialDetailUrl(result.serial.serial_number)}>
                  <Button size="sm">View Serial &amp; Breakdown</Button>
                </Link>
                {canReprint && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() =>
                      setPrintLabels([
                        {
                          title: result.serial!.item_name,
                          subtitle: `Batch ${result.serial!.batch_code ?? "-"}`,
                          code: result.serial!.serial_number,
                          sku: result.serial!.item_sku,
                        },
                      ])
                    }
                  >
                    <Printer className="h-3.5 w-3.5" />
                    Reprint Label
                  </Button>
                )}
              </div>
            </CardContent>
          </Card>
        )}

      {result &&
        result.status === "matched" &&
        result.entity_type === "shipment" &&
        result.shipment && (
          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <CardTitle className="font-mono">
                    {String(result.shipment.shipment_code ?? result.barcode_value)}
                  </CardTitle>
                  <CardDescription>
                    Recipient: {String(result.shipment.snap_recipient_name ?? "")} —{" "}
                    {String(result.shipment.snap_city ?? "")},{" "}
                    {String(result.shipment.snap_country ?? "")}
                  </CardDescription>
                </div>
                <Badge variant="outline">
                  {String(result.shipment.status ?? "").replace(/_/g, " ")}
                </Badge>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="text-sm text-muted-foreground">
                Tracking: {String(result.shipment.tracking_number ?? "Manual / None")}
              </div>
              <Link to={`/shipments/${String(result.shipment.id)}`}>
                <Button size="sm">Open Shipment Details &amp; History</Button>
              </Link>
            </CardContent>
          </Card>
        )}

      <LabelPrintDialog
        open={Boolean(printLabels)}
        onOpenChange={(o) => !o && setPrintLabels(null)}
        labels={printLabels ?? []}
        isReprint={result?.entity_type === "serial_unit"}
      />

      <StockActionModal
        open={stockModal.open}
        onOpenChange={(open) => setStockModal((prev) => ({ ...prev, open }))}
        mode={stockModal.mode}
        item={stockModal.item}
      />

      <ItemFormModal
        open={itemModalOpen}
        onOpenChange={(open) => {
          setItemModalOpen(open);
          if (!open) {
            setQrPrefill(null);
          }
        }}
        existingItem={editingItem}
        initialPrefill={qrPrefill}
        onSaved={(info) => {
          const msgs = [
            info.isNew
              ? `Added item ${info.item.sku} (${info.item.name})`
              : `Updated item ${info.item.sku} (${info.item.name})`,
          ];
          if (info.barcodeLinked) msgs.push(`barcode ${info.barcodeLinked}`);
          if (info.barcodeError) msgs.push(`Barcode not saved: ${info.barcodeError}`);
          if (info.receivedQuantity) {
            msgs.push(`received ${info.receivedQuantity} ${info.item.unit_of_measure}`);
          }
          if (info.photoError) msgs.push(`Photo not saved: ${info.photoError}`);
          if (info.packUnitsError) msgs.push(`Pack units not saved: ${info.packUnitsError}`);
          setScanSuccess(msgs.join(" • "));
          lookUpQuietly(info.barcodeLinked || info.item.sku);
        }}
      />
      <ItemBarcodeDialog
        open={Boolean(barcodeDialogItem)}
        onOpenChange={(open) => !open && setBarcodeDialogItem(null)}
        item={barcodeDialogItem}
      />
    </div>
  );
}
