import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  ArrowDownToLine,
  ArrowLeftRight,
  Copy,
  Download,
  ExternalLink,
  Layers,
  Pencil,
  Plus,
  QrCode,
  Search,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import {
  categoryPath,
  CategoryOptions,
  ItemThumb,
  VariantChips,
} from "@/components/common/CatalogueBits";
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
import {
  canHaveVariants,
  VariantGeneratorDialog,
} from "@/features/items/VariantGeneratorDialog";
import { QrScanModal } from "@/features/scanner/QrScanModal";
import { apiRequest } from "@/lib/api";
import { useCanReceive } from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import { parseQrItemPayload, type QrItemPrefill } from "@/lib/qrItemParser";
import { getPrimaryReferenceUrl } from "@/lib/specUtils";
import { useServerSort } from "@/lib/tableSort";
import type {
  Brand,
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
  const [searchParams] = useSearchParams();
  const [stockStatus, setStockStatus] = useState(searchParams.get("stock_status") ?? "");
  const [brandId, setBrandId] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const sort = useServerSort(() => setPage(1));

  const [formOpen, setFormOpen] = useState(false);
  const [barcodeItem, setBarcodeItem] = useState<ItemWithStock | null>(null);
  const [deleteItemTarget, setDeleteItemTarget] = useState<ItemWithStock | null>(null);
  const [scanOpen, setScanOpen] = useState(false);
  const [qrPrefill, setQrPrefill] = useState<QrItemPrefill | null>(null);
  const [scanNotice, setScanNotice] = useState<{
    variant: "success" | "warning";
    text: string;
  } | null>(null);
  const [variantItem, setVariantItem] = useState<ItemWithStock | null>(null);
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
      { search, itemType: effectiveType, categoryId, locationId, stockStatus, brandId, status, sort: sort.param, page },
    ],
    queryFn: () => {
      const params = new URLSearchParams();
      if (search.trim()) params.set("search", search.trim());
      if (effectiveType) params.set("item_type", effectiveType);
      if (categoryId) params.set("category_id", categoryId);
      if (locationId) params.set("location_id", locationId);
      if (stockStatus) params.set("stock_status", stockStatus);
      if (brandId) params.set("brand_id", brandId);
      if (status) params.set("status", status);
      if (sort.param) params.set("sort", sort.param);
      params.set("page", String(page));
      params.set("page_size", "25");
      return apiRequest<PaginatedResponse<ItemWithStock>>(`/items?${params.toString()}`);
    },
    placeholderData: keepPreviousData,
  });

  const categoriesQuery = useQuery({
    queryKey: ["categories"],
    queryFn: () => apiRequest<Category[]>("/categories"),
  });

  const brandsQuery = useQuery({
    queryKey: ["brands", "all"],
    queryFn: () => apiRequest<Brand[]>("/brands?include_inactive=true"),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });

  const canWriteItems = hasPermission("items:write");
  const canReceive = useCanReceive();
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
    if (brandId) params.set("brand_id", brandId);
    if (status) params.set("status", status);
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
                <option value="goods">Goods</option>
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
              <CategoryOptions categories={categoriesQuery.data ?? []} />
            </Select>

            <Select
              aria-label="Brand"
              value={brandId}
              onChange={(e) => {
                setBrandId(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All Brands</option>
              {(brandsQuery.data ?? []).map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}
                </option>
              ))}
            </Select>

            <Select
              aria-label="Status"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setPage(1);
              }}
            >
              <option value="">Active &amp; Discontinued</option>
              <option value="active">Active</option>
              <option value="discontinued">Discontinued</option>
              <option value="archived">Archived</option>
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
                  <option value="negative">Below Zero</option>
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
          <Table sortable={sort}>
            <TableHeader>
              <TableRow className="whitespace-nowrap">
                <TableHead sortKey="sku">SKU</TableHead>
                <TableHead sortKey="name">Name</TableHead>
                <TableHead sortKey="item_type">Type</TableHead>
                <TableHead sortKey="category">Category</TableHead>
                <TableHead sortKey="available" className="text-right">Available Loose</TableHead>
                <TableHead sortKey="on_order" className="text-right">On Order</TableHead>
                {canSeeCosts && <TableHead sortKey="unit_cost" className="text-right">Avg Cost</TableHead>}
                {canSeeCosts && <TableHead sortKey="stock_value" className="text-right">Stock Value</TableHead>}
                <TableHead>Status</TableHead>
                <TableHead className="sticky right-0 border-l bg-card text-right">Actions</TableHead>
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
                <TableRow key={item.id} className="whitespace-nowrap [&>td]:py-2">
                  <TableCell className="font-mono text-xs font-semibold">
                    <Link to={`/inventory/${item.id}`} className="text-primary hover:underline">
                      {item.sku}
                    </Link>
                  </TableCell>
                  <TableCell className="min-w-[280px] max-w-[420px] whitespace-normal">
                    <div className="flex items-center gap-2.5">
                      <ItemThumb item={item} />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <Link
                            to={`/inventory/${item.id}`}
                            title={item.name}
                            className="line-clamp-2 min-w-0 font-medium leading-tight hover:underline"
                          >
                            {item.name}
                          </Link>
                          <span className="flex shrink-0 gap-1 whitespace-nowrap">
                            <VariantChips item={item} hideNamed />
                            {item.status === "discontinued" && (
                              <Badge variant="warning" className="text-[10px]">
                                Discontinued
                              </Badge>
                            )}
                            {item.is_recurring && (
                              <Badge variant="secondary" className="font-mono text-[10px]">
                                Recurring • {item.billing_period_months ?? 12} mo
                              </Badge>
                            )}
                          </span>
                        </div>
                        {(item.name_bn ||
                          item.part_number ||
                          (isService && item.selling_price) ||
                          primaryRefUrl) && (
                          <div className="flex items-center gap-x-2 text-xs text-muted-foreground">
                            {item.name_bn && (
                              <span lang="bn" title={item.name_bn} className="truncate">
                                {item.name_bn}
                              </span>
                            )}
                            {(item.part_number || (isService && item.selling_price)) && (
                              <span className="truncate">
                                {[
                                  item.part_number,
                                  isService && item.selling_price
                                    ? `Rate: ${formatCurrency(item.selling_price, symbol)} / ${item.unit_of_measure}`
                                    : null,
                                ]
                                  .filter(Boolean)
                                  .join(" • ")}
                              </span>
                            )}
                            {primaryRefUrl && (
                              <a
                                href={primaryRefUrl.href}
                                target="_blank"
                                rel="noopener noreferrer"
                                title={primaryRefUrl.href}
                                onClick={(e) => e.stopPropagation()}
                                className="inline-flex shrink-0 items-center gap-1 font-medium text-primary hover:underline"
                              >
                                {primaryRefUrl.label}
                                <ExternalLink className="h-3 w-3" />
                              </a>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline">{formatItemType(item.item_type)}</Badge>
                  </TableCell>
                  <TableCell
                    className="max-w-[200px] truncate text-sm text-muted-foreground"
                    title={categoryPath(item)}
                  >
                    {categoryPath(item)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-sm">
                    {isService ? (
                      <span className="text-xs text-muted-foreground">
                        Non-stock ({item.unit_of_measure})
                      </span>
                    ) : (
                      <span className={Number(item.total_available) < 0 ? "text-destructive" : undefined}>
                        {formatNumber(item.total_available)} {item.unit_of_measure}
                      </span>
                    )}
                    {Number(item.total_expired) > 0 && (
                      <div className="text-xs text-destructive">
                        {formatNumber(item.total_expired)} expired
                      </div>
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
                    {item.negative_location_count > 0 && (
                      <div className="mt-1 text-xs text-destructive">
                        Below zero in {item.negative_location_count}{" "}
                        {item.negative_location_count === 1 ? "location" : "locations"}
                      </div>
                    )}
                  </TableCell>
                  <TableCell className="sticky right-0 border-l bg-card text-right">
                    <div className="inline-flex items-center [&>button]:h-8 [&>button]:w-8 [&>button]:p-0">
                      {!isService && canReceive(item) && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            setStockModal({ open: true, mode: "receive", item })
                          }
                          title="Receive stock"
                          aria-label="Receive stock"
                        >
                          <ArrowDownToLine className="h-3.5 w-3.5" />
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
                          aria-label="Transfer between locations"
                        >
                          <ArrowLeftRight className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setBarcodeItem(item)}
                        title="Create / print item barcode"
                        aria-label="Create or print barcode"
                      >
                        <QrCode className="h-3.5 w-3.5" />
                      </Button>
                      {canWriteItems && (
                        <>
                          {canHaveVariants(item) && (
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => setVariantItem(item)}
                              title="Make variants (size, colour, material)"
                              aria-label="Make variants"
                            >
                              <Layers className="h-3.5 w-3.5" />
                            </Button>
                          )}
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
                            aria-label="Clone item"
                          >
                            <Copy className="h-3.5 w-3.5" />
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
                            title="Edit item"
                            aria-label="Edit item"
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-destructive hover:text-destructive"
                            onClick={() => setDeleteItemTarget(item)}
                            title="Delete or archive item"
                            aria-label="Delete or archive item"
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
        defaultItemType={fixedItemType ?? "goods"}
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
          if (info.barcodeLinked) parts.push(`barcode ${info.barcodeLinked}`);
          if (info.receivedQuantity) parts.push(`received ${info.receivedQuantity} ${info.item.unit_of_measure}`);
          if (info.barcodeError) parts.push(`Barcode not saved: ${info.barcodeError}`);
          if (info.receiveError) parts.push(`Stock note: ${info.receiveError}`);
          if (info.photoError) parts.push(`Photo not saved: ${info.photoError}`);
          if (info.packUnitsError) parts.push(`Pack units not saved: ${info.packUnitsError}`);
          setScanNotice({
            variant:
              info.barcodeError || info.receiveError || info.photoError || info.packUnitsError
                ? "warning"
                : "success",
            text: parts.join(" • "),
          });
        }}
      />

      <VariantGeneratorDialog
        item={variantItem}
        onOpenChange={(open) => !open && setVariantItem(null)}
        onCreated={(result) =>
          setScanNotice({
            variant: "success",
            text: `Created ${result.created.length} variant(s) in "${result.group.name}".`,
          })
        }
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
