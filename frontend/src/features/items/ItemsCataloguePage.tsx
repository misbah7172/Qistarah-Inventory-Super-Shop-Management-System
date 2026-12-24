import { useQuery } from "@tanstack/react-query";
import {
  ArrowDownToLine,
  ArrowLeftRight,
  Copy,
  Download,
  ExternalLink,
  Plus,
  QrCode,
  Search,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import {
  formatCurrency,
  formatItemType,
  formatNumber,
  StockStatusBadge,
} from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import { COSTS_PERMISSION } from "@/lib/costs";
import { ItemBarcodeDialog } from "@/features/items/ItemBarcodeDialog";
import { ItemDeleteDialog } from "@/features/items/ItemDeleteDialog";
import { ItemFormModal } from "@/features/items/ItemFormModal";
import {
  StockActionModal,
  type StockActionMode,
} from "@/features/items/StockActionModal";
import { QrScanModal } from "@/features/scanner/QrScanModal";
import { apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { parseQrItemPayload, type QrItemPrefill } from "@/lib/qrItemParser";
import { getPrimaryReferenceUrl } from "@/lib/specUtils";
import type {
  Category,
  ItemType,
  ItemWithStock,
  Location,
  PaginatedResponse,
} from "@/types/api";

interface ItemsCataloguePageProps {
  title?: string;
  fixedItemType?: ItemType;
}

export function ItemsCataloguePage({
  title = "Inventory",
  fixedItemType,
}: ItemsCataloguePageProps) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const [search, setSearch] = useState("");
  const [itemType, setItemType] = useState<string>(fixedItemType ?? "");
  const [categoryId, setCategoryId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [stockStatus, setStockStatus] = useState("");
  const [page, setPage] = useState(1);

  const [formOpen, setFormOpen] = useState(false);
  const [barcodeItem, setBarcodeItem] = useState<ItemWithStock | null>(null);
  const [deleteItemTarget, setDeleteItemTarget] = useState<ItemWithStock | null>(null);
  const [scanOpen, setScanOpen] = useState(false);
  const [qrPrefill, setQrPrefill] = useState<QrItemPrefill | null>(null);
  const [scanNotice, setScanNotice] = useState<{
    variant: "success" | "warning";
    text: string;
  } | null>(null);
  const [editingItem, setEditingItem] = useState<ItemWithStock | null>(null);
  const [cloneItem, setCloneItem] = useState<ItemWithStock | null>(null);
  const [stockModal, setStockModal] = useState<{
    open: boolean;
    mode: StockActionMode;
    item: ItemWithStock | null;
  }>({ open: false, mode: "receive", item: null });

  const effectiveType = fixedItemType ?? itemType;

  const itemsQuery = useQuery({
    queryKey: [
      "items",
      { search, itemType: effectiveType, categoryId, locationId, stockStatus, page },
    ],
    queryFn: () => {
      const params = new URLSearchParams();
      if (search.trim()) params.set("search", search.trim());
      if (effectiveType) params.set("item_type", effectiveType);
      if (categoryId) params.set("category_id", categoryId);
      if (locationId) params.set("location_id", locationId);
      if (stockStatus) params.set("stock_status", stockStatus);
      params.set("page", String(page));
      params.set("page_size", "25");
      return apiRequest<PaginatedResponse<ItemWithStock>>(`/items?${params.toString()}`);
    },
  });

  const categoriesQuery = useQuery({
    queryKey: ["categories"],
    queryFn: () => apiRequest<Category[]>("/categories"),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });

  const canWriteItems = hasPermission("items:write");
  const canReceive = hasPermission("stock:receive");
  const canTransfer = hasPermission("stock:transfer");
  const canSeeCosts = hasPermission(COSTS_PERMISSION);

  const data = itemsQuery.data;
  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  const handleExportCsv = () => {
    const params = new URLSearchParams();
    if (search.trim()) params.set("search", search.trim());
    if (effectiveType) params.set("item_type", effectiveType);
    if (categoryId) params.set("category_id", categoryId);
    if (locationId) params.set("location_id", locationId);
    if (stockStatus) params.set("stock_status", stockStatus);
    const qs = params.toString();
    window.location.href = `/api/items/export${qs ? `?${qs}` : ""}`;
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={handleExportCsv}>
            <Download className="h-4 w-4" />
            Export CSV
          </Button>
          {canWriteItems && (
            <>
              <Button
                variant="outline"
                onClick={() => {
                  setScanNotice(null);
                  setScanOpen(true);
                }}
              >
                <QrCode className="h-4 w-4" />
                Scan QR to Add Item
              </Button>
              <Button
                onClick={() => {
                  setEditingItem(null);
                  setCloneItem(null);
                  setQrPrefill(null);
                  setFormOpen(true);
                }}
              >
                <Plus className="h-4 w-4" />
                New Item
              </Button>
            </>
          )}
        </div>
      </div>

      {scanNotice && <Alert variant={scanNotice.variant}>{scanNotice.text}</Alert>}

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm font-medium">Search &amp; Filters</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
            <div className="relative lg:col-span-2">
              <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                placeholder="Search SKU, name, part number, brand..."
                className="pl-9"
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setPage(1);
                }}
              />
            </div>

            {!fixedItemType && (
              <Select
                value={itemType}
                onChange={(e) => {
                  setItemType(e.target.value);
                  setPage(1);
                }}
              >
                <option value="">All Item Types</option>
                <option value="component">Component</option>
                <option value="factory_module">Factory Module</option>
                <option value="custom_module">Custom Module</option>
                <option value="finished_device">Finished Machine</option>
                <option value="service">Service</option>
              </Select>
            )}

            <Select
              value={categoryId}
              onChange={(e) => {
                setCategoryId(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All Categories</option>
              {(categoriesQuery.data ?? []).map((cat) => (
                <option key={cat.id} value={cat.id}>
                  {cat.name}
                </option>
              ))}
            </Select>

            {fixedItemType !== "service" && (
              <>
                <Select
                  value={locationId}
                  onChange={(e) => {
                    setLocationId(e.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">All Locations</option>
                  {(locationsQuery.data ?? []).map((loc) => (
                    <option key={loc.id} value={loc.id}>
                      {loc.code} — {loc.name}
                    </option>
                  ))}
                </Select>

                <Select
                  value={stockStatus}
                  onChange={(e) => {
                    setStockStatus(e.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">All Stock States</option>
                  <option value="in_stock">In Stock</option>
                  <option value="low_stock">Low Stock</option>
                  <option value="out_of_stock">Out of Stock</option>
                  <option value="service">Service (Non-Stock)</option>
                </Select>
              </>
            )}
          </div>
        </CardContent>
      </Card>

      {itemsQuery.isError && (
        <Alert variant="destructive">Failed to load items: {itemsQuery.error.message}</Alert>
      )}

      <Card>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>SKU</TableHead>
                <TableHead>Name</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Category</TableHead>
                <TableHead className="text-right">Available Loose</TableHead>
                <TableHead className="text-right">On Order</TableHead>
                {canSeeCosts && <TableHead className="text-right">Avg Cost</TableHead>}
                {canSeeCosts && <TableHead className="text-right">Stock Value</TableHead>}
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {itemsQuery.isLoading && (
                <TableRow>
                  <TableCell colSpan={canSeeCosts ? 10 : 8} className="py-8 text-center text-muted-foreground">
                    Loading inventory...
                  </TableCell>
                </TableRow>
              )}
              {!itemsQuery.isLoading && data && data.items.length === 0 && (
                <TableRow>
                  <TableCell colSpan={canSeeCosts ? 10 : 8} className="py-8 text-center text-muted-foreground">
                    No inventory items match the current filters.
                  </TableCell>
                </TableRow>
              )}
              {data?.items.map((item) => {
                const isService = item.item_type === "service";
                const primaryRefUrl = getPrimaryReferenceUrl(item.attributes);
                return (
                <TableRow key={item.id}>
                  <TableCell className="font-mono text-xs font-semibold">
                    <Link to={`/inventory/${item.id}`} className="text-primary hover:underline">
                      {item.sku}
                    </Link>
                  </TableCell>
                  <TableCell>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Link to={`/inventory/${item.id}`} className="font-medium hover:underline">
                        {item.name}
                      </Link>
                      {item.is_recurring && (
                        <Badge variant="secondary" className="font-mono text-[10px]">
                          Recurring • {item.billing_period_months ?? 12} mo
                        </Badge>
                      )}
                    </div>
                    {(item.part_number || (isService && item.selling_price) || primaryRefUrl) && (
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
                        {[
                          item.part_number,
                          isService && item.selling_price
                            ? `Rate: ${formatCurrency(item.selling_price, symbol)} / ${item.unit_of_measure}`
                            : null,
                        ]
                          .filter(Boolean)
                          .join(" • ")}
                        {primaryRefUrl && (
                          <a
                            href={primaryRefUrl.href}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={primaryRefUrl.href}
                            onClick={(e) => e.stopPropagation()}
                            className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
                          >
                            {primaryRefUrl.label}
                            <ExternalLink className="h-3 w-3" />
                          </a>
                        )}
                      </div>
                    )}
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline">{formatItemType(item.item_type)}</Badge>
                  </TableCell>
                  <TableCell className="text-sm text-muted-foreground">
                    {item.category_name ?? "—"}
                  </TableCell>
                  <TableCell className="text-right font-mono text-sm">
                    {isService ? (
                      <span className="text-xs text-muted-foreground">
                        Non-stock ({item.unit_of_measure})
                      </span>
                    ) : (
                      `${formatNumber(item.total_available)} ${item.unit_of_measure}`
                    )}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {Number(item.total_on_order) > 0 ? (
                      <Badge variant="default" className="font-mono text-[11px]">
                        +{formatNumber(item.total_on_order)}
                      </Badge>
                    ) : (
                      <span className="text-muted-foreground">0</span>
                    )}
                  </TableCell>
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono text-xs text-muted-foreground">
                      {formatCurrency(item.unit_cost, symbol)}
                    </TableCell>
                  )}
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono text-xs font-medium">
                      {isService ? "—" : formatCurrency(item.total_stock_value, symbol)}
                    </TableCell>
                  )}
                  <TableCell>
                    <StockStatusBadge status={item.stock_status} />
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="inline-flex items-center gap-1">
                      {!isService && canReceive && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            setStockModal({ open: true, mode: "receive", item })
                          }
                          title="Receive stock"
                        >
                          <ArrowDownToLine className="h-3.5 w-3.5" />
                          Receive
                        </Button>
                      )}
                      {!isService && canTransfer && (
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() =>
                            setStockModal({ open: true, mode: "transfer", item })
                          }
                          title="Transfer between locations"
                        >
                          <ArrowLeftRight className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setBarcodeItem(item)}
                        title="Create / print item barcode"
                      >
                        <QrCode className="h-3.5 w-3.5" />
                      </Button>
                      {canWriteItems && (
                        <>
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => {
                              setEditingItem(null);
                              setCloneItem(item);
                              setQrPrefill(null);
                              setFormOpen(true);
                            }}
                            title="Clone item as template for another SKU or model"
                          >
                            <Copy className="h-3.5 w-3.5" />
                            Clone
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => {
                              setEditingItem(item);
                              setCloneItem(null);
                              setQrPrefill(null);
                              setFormOpen(true);
                            }}
                          >
                            Edit
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-destructive hover:text-destructive"
                            onClick={() => setDeleteItemTarget(item)}
                            title="Delete or archive item"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        </>
                      )}
                    </div>
                  </TableCell>
                </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {data && data.total > data.page_size && (
        <div className="flex items-center justify-between text-sm text-muted-foreground">
          <span>
            Showing page {data.page} of {totalPages} ({data.total} items)
          </span>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={page <= 1}
              onClick={() => setPage((p) => p - 1)}
            >
              Previous
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </Button>
          </div>
        </div>
      )}

      <QrScanModal
        open={scanOpen}
        onOpenChange={setScanOpen}
        onResolved={(rawCode, res) => {
          if (res.status === "matched" && res.item) {
            setEditingItem(res.item);
            setCloneItem(null);
            setQrPrefill(null);
            setFormOpen(true);
            return;
          }
          if (res.status === "matched" && res.entity_type === "shipment") {
            setScanNotice({
              variant: "warning",
              text: `Scanned code '${res.barcode_value}' belongs to a shipment, not an inventory item.`,
            });
            return;
          }
          setEditingItem(null);
          setCloneItem(null);
          setQrPrefill(parseQrItemPayload(rawCode, fixedItemType));
          setFormOpen(true);
        }}
      />

      <ItemFormModal
        open={formOpen}
        onOpenChange={(open) => {
          setFormOpen(open);
          if (!open) {
            setQrPrefill(null);
            setCloneItem(null);
            setEditingItem(null);
          }
        }}
        existingItem={editingItem}
        cloneFromItem={cloneItem}
        defaultItemType={fixedItemType ?? "component"}
        initialPrefill={qrPrefill}
        onSaved={(info) => {
          const parts = [
            info.isNew
              ? `Added item ${info.item.sku} (${info.item.name})`
              : `Updated item ${info.item.sku} (${info.item.name})`,
          ];
          if (info.bomLineCount && info.bomLineCount > 0) {
            parts.push(`BOM saved (${info.bomLineCount} items)`);
          }
          if (info.barcodeLinked) parts.push(`QR linked (${info.barcodeLinked})`);
          if (info.receivedQuantity) parts.push(`received ${info.receivedQuantity} ${info.item.unit_of_measure}`);
          if (info.barcodeError) parts.push(`QR note: ${info.barcodeError}`);
          if (info.receiveError) parts.push(`Stock note: ${info.receiveError}`);
          setScanNotice({
            variant: info.barcodeError || info.receiveError ? "warning" : "success",
            text: parts.join(" • "),
          });
        }}
      />

      <StockActionModal
        open={stockModal.open}
        onOpenChange={(open) => setStockModal((prev) => ({ ...prev, open }))}
        mode={stockModal.mode}
        item={stockModal.item}
      />

      <ItemBarcodeDialog
        open={Boolean(barcodeItem)}
        onOpenChange={(open) => !open && setBarcodeItem(null)}
        item={barcodeItem}
      />

      <ItemDeleteDialog
        open={Boolean(deleteItemTarget)}
        onOpenChange={(open) => !open && setDeleteItemTarget(null)}
        item={deleteItemTarget}
        onCompleted={(action, target) =>
          setScanNotice({
            variant: "success",
            text:
              action === "deleted"
                ? `Deleted item ${target.sku} (${target.name}).`
                : `Archived item ${target.sku} (${target.name}).`,
          })
        }
      />
    </div>
  );
}
