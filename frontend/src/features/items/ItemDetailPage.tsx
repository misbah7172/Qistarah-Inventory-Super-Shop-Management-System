import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownToLine,
  ArrowLeft,
  ArrowLeftRight,
  Copy,
  Layers,
  Pencil,
  Printer,
  QrCode,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { categoryPath, ItemThumb, VariantChips } from "@/components/common/CatalogueBits";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import { ItemBatchesCard, ItemTrackingControl } from "@/features/inventory/ItemBatches";
import { ItemNegativeStockControl } from "@/features/inventory/NegativeStockSettings";
import { ItemReorderCard } from "@/features/inventory/ReorderLevels";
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
import { LabelPrintDialog } from "@/features/scanner/LabelPrintDialog";
import {
  formatRenewalStatus,
  renewalBadgeVariant,
} from "@/features/items/ServicesPage";
import { SpecValue } from "@/components/SpecValue";
import { apiRequest } from "@/lib/api";
import { useCanReceive } from "@/lib/batches";
import { COSTS_PERMISSION } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import { buildItemQrPayload } from "@/lib/qrItemParser";
import {
  formatSerialStatus,
  serialDetailUrl,
  serialStatusVariant,
} from "@/lib/serialUtils";
import { formatSpecLabel } from "@/lib/specUtils";
import type {
  Balance,
  BarcodeRecord,
  ItemWithStock,
  PaginatedResponse,
  SerialUnit,
  ServiceSubscription,
  StockMovement,
  VariantGroup,
} from "@/types/api";

export function ItemDetailPage() {
  const { itemId } = useParams<{ itemId: string }>();
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const canReceive = useCanReceive();
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const [printBarcode, setPrintBarcode] = useState<string | null>(null);
  const [barcodeDialogOpen, setBarcodeDialogOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [variantsOpen, setVariantsOpen] = useState(false);
  const [formModalState, setFormModalState] = useState<{
    open: boolean;
    mode: "edit" | "clone";
  }>({ open: false, mode: "edit" });
  const [savedBanner, setSavedBanner] = useState<{
    id?: string;
    sku: string;
    name: string;
    isNew: boolean;
    photoError?: string;
    barcodeError?: string;
    packUnitsError?: string;
  } | null>(null);
  const [stockModal, setStockModal] = useState<{
    open: boolean;
    mode: StockActionMode;
  }>({ open: false, mode: "receive" });

  const genBarcodeMut = useMutation({
    mutationFn: () =>
      apiRequest<BarcodeRecord>(`/barcodes/items/${itemId}/generate`, {
        method: "POST",
      }),
    onSuccess: (bc) => {
      queryClient.invalidateQueries({ queryKey: ["barcodes"] });
      setPrintBarcode(bc.barcode_value);
    },
  });

  const itemQuery = useQuery({
    queryKey: ["item", itemId],
    queryFn: () => apiRequest<ItemWithStock>(`/items/${itemId}`),
    enabled: Boolean(itemId),
  });

  const variantGroupId = itemQuery.data?.variant_group_id;
  const variantGroupQuery = useQuery({
    queryKey: ["variant-groups", variantGroupId],
    queryFn: () => apiRequest<VariantGroup>(`/variant-groups/${variantGroupId}`),
    enabled: Boolean(variantGroupId),
  });

  const balancesQuery = useQuery({
    queryKey: ["balances", itemId],
    queryFn: () => apiRequest<Balance[]>(`/inventory/balances?item_id=${itemId}`),
    enabled: Boolean(itemId),
  });

  const movementsQuery = useQuery({
    queryKey: ["movements", { itemId }],
    queryFn: () =>
      apiRequest<PaginatedResponse<StockMovement>>(
        `/movements?item_id=${itemId}&page=1&page_size=25`
      ),
    enabled: Boolean(itemId),
  });

  const serviceSubsQuery = useQuery({
    queryKey: ["service-subscriptions", { itemId }],
    queryFn: () =>
      apiRequest<ServiceSubscription[]>(`/service-subscriptions?service_item_id=${itemId}`),
    enabled: Boolean(itemId && itemQuery.data?.item_type === "service"),
  });

  const itemSerialsQuery = useQuery({
    queryKey: ["serials", { itemId }],
    queryFn: () => apiRequest<SerialUnit[]>(`/serials?item_id=${itemId}`),
    enabled: Boolean(itemId && itemQuery.data?.item_type !== "service"),
  });

  if (itemQuery.isLoading) {
    return <div className="text-sm text-muted-foreground">Loading item details...</div>;
  }

  if (itemQuery.isError || !itemQuery.data) {
    return (
      <Alert variant="destructive">
        {itemQuery.error?.message ?? "Unable to load inventory item."}
      </Alert>
    );
  }

  const item = itemQuery.data;
  const isService = item.item_type === "service";
  const attrEntries = Object.entries(item.attributes ?? {});

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <Link
            to="/inventory"
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Back to Inventory
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold tracking-tight">{item.name}</h1>
            <Badge variant="outline" className="font-mono">
              {item.sku}
            </Badge>
            <Badge variant="secondary">{formatItemType(item.item_type)}</Badge>
            {item.is_recurring && (
              <Badge variant="outline" className="font-mono">
                Recurring • {item.billing_period_months ?? 12} mo
              </Badge>
            )}
            <StockStatusBadge status={item.stock_status} />
            {item.status === "discontinued" && <Badge variant="warning">Discontinued</Badge>}
            <VariantChips item={item} />
          </div>
          {item.name_bn && (
            <p lang="bn" className="text-sm">
              {item.name_bn}
            </p>
          )}
          {item.description && (
            <p className="text-sm text-muted-foreground">{item.description}</p>
          )}
        </div>

        <div className="flex flex-wrap gap-2">
          {!isService && canReceive(item) && (
            <Button
              size="sm"
              onClick={() => setStockModal({ open: true, mode: "receive" })}
            >
              <ArrowDownToLine className="h-3.5 w-3.5" />
              Receive Stock
            </Button>
          )}
          {!isService && hasPermission("stock:transfer") && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => setStockModal({ open: true, mode: "transfer" })}
            >
              <ArrowLeftRight className="h-3.5 w-3.5" />
              Transfer
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={() => setBarcodeDialogOpen(true)}
          >
            <QrCode className="h-3.5 w-3.5" />
            Barcodes &amp; Print
          </Button>
          {hasPermission("barcodes:write") && (
            <Button
              variant="outline"
              size="sm"
              disabled={genBarcodeMut.isPending}
              onClick={() => genBarcodeMut.mutate()}
            >
              <Printer className="h-3.5 w-3.5" />
              Quick Print Label
            </Button>
          )}
          {hasPermission("items:write") && (
            <>
              {canHaveVariants(item) && (
                <Button variant="outline" size="sm" onClick={() => setVariantsOpen(true)}>
                  <Layers className="h-3.5 w-3.5" />
                  Make variants
                </Button>
              )}
              <Button
                variant="outline"
                size="sm"
                onClick={() => setFormModalState({ open: true, mode: "clone" })}
                title="Clone this item as a template for another SKU or model"
              >
                <Copy className="h-3.5 w-3.5" />
                Clone
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setFormModalState({ open: true, mode: "edit" })}
              >
                <Pencil className="h-3.5 w-3.5" />
                Edit
              </Button>
              <Button
                variant="destructive"
                size="sm"
                onClick={() => setDeleteOpen(true)}
              >
                <Trash2 className="h-3.5 w-3.5" />
                Delete
              </Button>
            </>
          )}
        </div>
      </div>

      {savedBanner && (
        <Alert
          variant={
            savedBanner.photoError || savedBanner.barcodeError || savedBanner.packUnitsError
              ? "warning"
              : "success"
          }
          className="flex flex-wrap items-center justify-between gap-2"
        >
          <span>
            {savedBanner.isNew
              ? `Created cloned item ${savedBanner.sku} (${savedBanner.name}).`
              : `Updated item ${savedBanner.sku}.`}
            {savedBanner.photoError && ` Photo not saved: ${savedBanner.photoError}`}
            {savedBanner.barcodeError && ` Barcode not saved: ${savedBanner.barcodeError}`}
            {savedBanner.packUnitsError &&
              ` Pack units not saved: ${savedBanner.packUnitsError}`}
          </span>
          {savedBanner.isNew && savedBanner.id && (
            <Link
              to={`/inventory/${savedBanner.id}`}
              className="font-medium underline underline-offset-4"
            >
              Open {savedBanner.sku} &rarr;
            </Link>
          )}
        </Alert>
      )}

      {item.units.some((u) => u.is_active) && (
        <p className="text-sm text-muted-foreground">
          Pack units:{" "}
          {item.units
            .filter((u) => u.is_active)
            .map((u) => `1 ${u.unit_code} = ${formatNumber(u.factor_to_base)} ${item.unit_of_measure}`)
            .join(", ")}
        </p>
      )}

      {isService ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>Service Type / Unit</CardDescription>
              <CardTitle className="text-2xl font-mono">Non-Stock ({item.unit_of_measure})</CardTitle>
            </CardHeader>
          </Card>
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>On Order (Open POs)</CardDescription>
              <CardTitle className="text-2xl font-mono">
                {formatNumber(item.total_on_order)} {item.unit_of_measure}
              </CardTitle>
            </CardHeader>
          </Card>
          {canSeeCosts && (
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>Service Cost</CardDescription>
                <CardTitle className="text-2xl font-mono">
                  {formatCurrency(item.unit_cost, symbol)}
                </CardTitle>
              </CardHeader>
            </Card>
          )}
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>Service Price / Rate</CardDescription>
              <CardTitle className="text-2xl font-mono">
                {item.selling_price ? formatCurrency(item.selling_price, symbol) : "—"}
              </CardTitle>
            </CardHeader>
          </Card>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-6">
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>Available Loose Stock</CardDescription>
              <CardTitle className="text-2xl font-mono">
                {formatNumber(item.total_available)} {item.unit_of_measure}
              </CardTitle>
              {Number(item.total_expired) > 0 && (
                <p className="text-xs text-destructive">
                  {formatNumber(item.total_expired)} {item.unit_of_measure} expired, not counted
                </p>
              )}
            </CardHeader>
          </Card>
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>On Order (Open POs)</CardDescription>
              <CardTitle className="text-2xl font-mono">
                {formatNumber(item.total_on_order)} {item.unit_of_measure}
              </CardTitle>
            </CardHeader>
          </Card>
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>Total On Hand</CardDescription>
              <CardTitle className="text-2xl font-mono">
                {formatNumber(item.total_on_hand)} {item.unit_of_measure}
              </CardTitle>
            </CardHeader>
          </Card>
          {canSeeCosts && (
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>Avg Unit Cost</CardDescription>
                <CardTitle className="text-2xl font-mono">
                  {formatCurrency(item.unit_cost, symbol)}
                </CardTitle>
              </CardHeader>
            </Card>
          )}
          {canSeeCosts && (
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>On-Hand Stock Value</CardDescription>
                <CardTitle className="text-2xl font-mono">
                  {formatCurrency(item.total_stock_value, symbol)}
                </CardTitle>
              </CardHeader>
            </Card>
          )}
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>
                {item.effective_reorder_level === null
                  ? "Default Reorder Level"
                  : "Reorder Level (this branch)"}
              </CardDescription>
              <CardTitle className="text-2xl font-mono">
                {formatNumber(item.effective_reorder_level ?? item.min_stock_threshold)}{" "}
                {item.unit_of_measure}
              </CardTitle>
              {item.effective_reorder_level === null && item.low_branch_count > 0 && (
                <p className="text-xs text-amber-700">
                  Low in {item.low_branch_count}{" "}
                  {item.low_branch_count === 1 ? "branch" : "branches"}
                </p>
              )}
            </CardHeader>
          </Card>
        </div>
      )}

      {!isService && !item.is_archived && <ItemReorderCard itemId={item.id} />}

      {variantGroupId && (
        <Card>
          <CardHeader>
            <CardTitle>
              Variants{variantGroupQuery.data ? ` — ${variantGroupQuery.data.name}` : ""}
            </CardTitle>
          </CardHeader>
          <CardContent>
            {variantGroupQuery.isError && (
              <Alert variant="destructive">{variantGroupQuery.error.message}</Alert>
            )}
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {variantGroupQuery.data?.members.map((member) => (
                <Link
                  key={member.id}
                  to={`/inventory/${member.id}`}
                  aria-current={member.id === item.id ? "page" : undefined}
                  className={`flex items-center gap-2.5 rounded-md border p-2 hover:bg-muted/50 ${
                    member.id === item.id ? "border-primary bg-primary/5" : ""
                  }`}
                >
                  <ItemThumb item={member} />
                  <span className="min-w-0">
                    <span className="flex flex-wrap gap-1">
                      <VariantChips item={member} />
                    </span>
                    <span className="block truncate font-mono text-xs text-muted-foreground">
                      {member.sku}
                      {member.selling_price &&
                        ` • ${formatCurrency(member.selling_price, symbol)}`}
                      {member.status !== "active" && ` • ${member.status}`}
                    </span>
                  </span>
                </Link>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle>Item Specifications</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            {item.image_url && (
              <a href={item.image_url} target="_blank" rel="noopener noreferrer">
                <img
                  src={item.image_url}
                  alt={item.name}
                  className="mb-3 max-h-64 w-full rounded border bg-background object-contain"
                />
              </a>
            )}
            <div className="flex justify-between">
              <span className="text-muted-foreground">Category</span>
              <span>{categoryPath(item)}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Brand</span>
              <span>{item.brand ?? "—"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Supplier</span>
              <span>{item.supplier ?? "—"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Part Number</span>
              <span className="font-mono">{item.part_number ?? "—"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Retail Price (incl. VAT)</span>
              <span className="font-mono">
                {item.selling_price ? formatCurrency(item.selling_price, symbol) : "—"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">VAT %</span>
              <span className="font-mono" title="Saved for later. Not added to bills yet.">
                {formatNumber(item.vat_rate)}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">HS code</span>
              <span className="font-mono">{item.hs_code ?? "—"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">
                {isService ? "Billing Schedule" : "Serialized Tracking"}
              </span>
              <span>
                {isService
                  ? item.is_recurring
                    ? `Recurring every ${item.billing_period_months ?? 12} months`
                    : "One-Time Service"
                  : item.is_serialized
                    ? "Enabled"
                    : "Quantity-based"}
              </span>
            </div>
            <ItemTrackingControl item={item} />
            {!isService && <ItemNegativeStockControl item={item} />}
            {attrEntries.map(([k, v]) => (
              <div key={k} className="flex items-center justify-between gap-3">
                <span className="shrink-0 text-muted-foreground">{formatSpecLabel(k)}</span>
                <SpecValue
                  value={v}
                  specKey={k}
                  truncate
                  className="max-w-[220px] text-right"
                />
              </div>
            ))}
          </CardContent>
        </Card>

        {isService && (
          <Card className="lg:col-span-2">
            <CardHeader className="flex flex-row items-center justify-between">
              <div>
                <CardTitle>Recurring Service Schedules</CardTitle>
              </div>
              <Link to="/services" className="text-xs font-medium text-primary hover:underline">
                Manage Renewals →
              </Link>
            </CardHeader>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Code</TableHead>
                    <TableHead>Client / Vendor</TableHead>
                    <TableHead>Cycle</TableHead>
                    <TableHead>Next Renewal</TableHead>
                    <TableHead>Status</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(serviceSubsQuery.data ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={5} className="py-6 text-center text-muted-foreground">
                        No recurring schedules recorded yet for this service.
                      </TableCell>
                    </TableRow>
                  ) : (
                    serviceSubsQuery.data?.map((sub) => (
                      <TableRow key={sub.id}>
                        <TableCell className="font-mono text-xs font-medium">
                          {sub.subscription_code}
                        </TableCell>
                        <TableCell>
                          <div className="text-sm font-medium">{sub.party_name}</div>
                          {sub.reference_label && (
                            <div className="font-mono text-xs text-muted-foreground">
                              <SpecValue value={sub.reference_label} />
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {sub.billing_period_months} mo
                        </TableCell>
                        <TableCell className="font-mono text-xs">{sub.next_renewal_date}</TableCell>
                        <TableCell>
                          <Badge variant={renewalBadgeVariant(sub.renewal_status)}>
                            {formatRenewalStatus(sub)}
                          </Badge>
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        )}

        {!isService && (
          <Card className="lg:col-span-2">
            <CardHeader>
              <CardTitle>Stock by Location</CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Location</TableHead>
                    <TableHead className="text-right">On Hand</TableHead>
                    <TableHead className="text-right">Reserved</TableHead>
                    <TableHead className="text-right">Available</TableHead>
                    {canSeeCosts && (
                      <TableHead className="text-right">Warehouse Cost (WAC)</TableHead>
                    )}
                    {canSeeCosts && (
                      <TableHead className="text-right">Stock Value</TableHead>
                    )}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(balancesQuery.data ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={canSeeCosts ? 6 : 4} className="py-6 text-center text-muted-foreground">
                        No balance records yet at any location.
                      </TableCell>
                    </TableRow>
                  ) : (
                    balancesQuery.data?.map((b) => (
                      <TableRow key={b.location_id}>
                        <TableCell>
                          <span className="font-mono font-medium">{b.location_code}</span> —{" "}
                          {b.location_name}
                        </TableCell>
                        <TableCell
                          className={`text-right font-mono ${
                            Number(b.quantity_on_hand) < 0 ? "text-destructive" : ""
                          }`}
                        >
                          {formatNumber(b.quantity_on_hand)}
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {formatNumber(b.quantity_reserved)}
                        </TableCell>
                        <TableCell className="text-right font-mono font-medium">
                          {formatNumber(b.quantity_available)}
                          {Number(b.quantity_expired) > 0 && (
                            <div className="text-xs font-normal text-destructive">
                              {formatNumber(b.quantity_expired)} expired
                            </div>
                          )}
                        </TableCell>
                        {canSeeCosts && (
                          <TableCell className="text-right font-mono text-xs">
                            {formatCurrency(b.unit_cost, symbol)}
                          </TableCell>
                        )}
                        {canSeeCosts && (
                          <TableCell className="text-right font-mono text-xs font-medium">
                            {formatCurrency(b.stock_value, symbol)}
                          </TableCell>
                        )}
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        )}
      </div>

      <ItemBatchesCard item={item} />

      {!isService && (item.is_serialized || (itemSerialsQuery.data ?? []).length > 0) && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle>
                Tracked Serial Numbers ({(itemSerialsQuery.data ?? []).length})
              </CardTitle>
            </div>
            {hasPermission("stock:receive") && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => setStockModal({ open: true, mode: "receive" })}
              >
                <ArrowDownToLine className="h-3.5 w-3.5" />
                Receive Serialized Units
              </Button>
            )}
          </CardHeader>
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Serial Number</TableHead>
                  <TableHead>Source / Batch</TableHead>
                  <TableHead>Location</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Attached Inside (Module / Machine)</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(itemSerialsQuery.data ?? []).length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={5} className="py-6 text-center text-muted-foreground">
                      No serial numbers registered yet. Receive stock or complete a build batch to
                      register unit serials.
                    </TableCell>
                  </TableRow>
                ) : (
                  itemSerialsQuery.data?.map((su) => (
                    <TableRow key={su.id}>
                      <TableCell className="font-mono text-xs font-semibold">
                        <Link
                          to={serialDetailUrl(su.serial_number)}
                          className="text-primary hover:underline"
                        >
                          {su.serial_number}
                        </Link>
                      </TableCell>
                      <TableCell className="font-mono text-xs">
                        {su.batch_code ?? "Received Stock"}
                      </TableCell>
                      <TableCell className="font-mono text-xs">
                        {su.location_code ?? "—"}
                      </TableCell>
                      <TableCell>
                        <Badge variant={serialStatusVariant(su.status)}>
                          {formatSerialStatus(su.status)}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-xs">
                        {su.parent_serial_number ? (
                          <div className="space-y-0.5">
                            <div>
                              <Link
                                to={serialDetailUrl(su.parent_serial_number)}
                                className="font-mono font-semibold text-primary hover:underline"
                              >
                                {su.parent_serial_number}
                              </Link>{" "}
                              {su.parent_item_name && (
                                <span className="text-muted-foreground">
                                  ({su.parent_item_name})
                                </span>
                              )}
                            </div>
                            {su.root_machine_serial &&
                              su.root_machine_serial !== su.parent_serial_number && (
                                <div className="text-[11px] text-muted-foreground">
                                  Root Machine:{" "}
                                  <Link
                                    to={serialDetailUrl(su.root_machine_serial)}
                                    className="font-mono font-medium text-primary hover:underline"
                                  >
                                    {su.root_machine_serial}
                                  </Link>
                                </div>
                              )}
                          </div>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Recent Stock Movements</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Timestamp</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Location</TableHead>
                <TableHead className="text-right">Delta</TableHead>
                {canSeeCosts && (
                  <TableHead className="text-right">Total Cost</TableHead>
                )}
                <TableHead>Reference / Reason</TableHead>
                <TableHead>User</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(movementsQuery.data?.items ?? []).length === 0 ? (
                <TableRow>
                  <TableCell colSpan={canSeeCosts ? 7 : 6} className="py-6 text-center text-muted-foreground">
                    No movements recorded yet for this item.
                  </TableCell>
                </TableRow>
              ) : (
                movementsQuery.data?.items.map((m) => (
                  <TableRow key={m.id}>
                    <TableCell className="text-xs text-muted-foreground">
                      {new Date(m.created_at).toLocaleString()}
                    </TableCell>
                    <TableCell>
                      <Badge variant="outline">{m.movement_type}</Badge>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{m.location_code}</TableCell>
                    <TableCell className="text-right font-mono">
                      {Number(m.quantity_delta) > 0
                        ? `+${formatNumber(m.quantity_delta)}`
                        : formatNumber(m.quantity_delta)}{" "}
                      {m.unit_of_measure}
                    </TableCell>
                    {canSeeCosts && (
                      <TableCell className="text-right font-mono text-xs">
                        {formatCurrency(m.total_cost, symbol)}
                      </TableCell>
                    )}
                    <TableCell className="text-sm text-muted-foreground">
                      {[m.reference_id, m.reason].filter(Boolean).join(" — ") || "—"}
                    </TableCell>
                    <TableCell className="text-xs">{m.performed_by_username}</TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <VariantGeneratorDialog
        item={variantsOpen ? item : null}
        onOpenChange={setVariantsOpen}
      />

      <StockActionModal
        open={stockModal.open}
        onOpenChange={(open) => setStockModal((prev) => ({ ...prev, open }))}
        mode={stockModal.mode}
        item={item}
      />

      <LabelPrintDialog
        open={Boolean(printBarcode)}
        onOpenChange={(o) => !o && setPrintBarcode(null)}
        labels={
          printBarcode
            ? [
                {
                  title: item.name,
                  subtitle: formatItemType(item.item_type),
                  code: printBarcode,
                  qrValue: buildItemQrPayload(item, printBarcode),
                  sku: item.sku,
                  itemId: item.id,
                },
              ]
            : []
        }
      />

      <ItemBarcodeDialog
        open={barcodeDialogOpen}
        onOpenChange={setBarcodeDialogOpen}
        item={item}
      />

      <ItemDeleteDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        item={item}
        onCompleted={() => navigate("/inventory")}
      />

      <ItemFormModal
        open={formModalState.open}
        onOpenChange={(open) => setFormModalState((prev) => ({ ...prev, open }))}
        existingItem={formModalState.mode === "edit" ? item : null}
        cloneFromItem={formModalState.mode === "clone" ? item : null}
        onSaved={(info) =>
          setSavedBanner({
            id: info.item.id,
            sku: info.item.sku,
            name: info.item.name,
            isNew: info.isNew,
            photoError: info.photoError,
            barcodeError: info.barcodeError,
            packUnitsError: info.packUnitsError,
          })
        }
      />
    </div>
  );
}
