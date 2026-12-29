import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Boxes,
  Briefcase,
  CalendarClock,
  Package,
  Smartphone,
  Truck,
  Wallet,
} from "lucide-react";
import type { ComponentType } from "react";
import { Link } from "react-router-dom";

import { formatCurrency, formatNumber, StockStatusBadge } from "@/components/common/StockStatusBadge";
import { SpecValue } from "@/components/SpecValue";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import {
  formatRenewalStatus,
  renewalBadgeVariant,
} from "@/features/items/ServicesPage";
import { shipmentStatusVariant } from "@/features/shipments/ShipmentsListPage";
import { isHiddenModulePath } from "@/lib/modules";
import { apiRequest } from "@/lib/api";
import { ALL_BRANCHES, getActiveBranch } from "@/lib/branch";
import { COSTS_PERMISSION } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import { cn } from "@/lib/utils";
import type {
  BatchSummaryCounts,
  ItemWithStock,
  LowStockRow,
  LowStockSummary,
  PaginatedResponse,
  PurchaseOrderSummary,
  ServiceSubscription,
  ShipmentSummary,
  StockMovement,
} from "@/types/api";

/** KPI tile: label + icon never collide, long values shrink/truncate instead of overflowing. */
function StatCard({
  label,
  value,
  hint,
  icon: Icon,
  to,
  size = "lg",
  className,
}: {
  label: string;
  value: string;
  hint?: string;
  icon?: ComponentType<{ className?: string }>;
  to?: string;
  size?: "lg" | "sm";
  className?: string;
}) {
  const body = (
    <Card
      title={hint ? `${label}: ${hint}` : label}
      className={cn("h-full min-w-0", to && "transition-colors hover:bg-muted/40")}
    >
      <div className="flex h-full flex-col justify-between gap-2 p-4">
        <div className="flex items-start justify-between gap-2">
          <span className="min-w-0 text-sm leading-snug text-muted-foreground">{label}</span>
          {Icon && <Icon className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />}
        </div>
        <div
          className={cn(
            "truncate font-mono font-semibold tabular-nums tracking-tight",
            size === "lg" ? "text-xl sm:text-2xl" : "text-lg sm:text-xl"
          )}
        >
          {value}
        </div>
      </div>
    </Card>
  );
  return (
    <div className={cn("min-w-0", className)}>
      {to ? (
        <Link to={to} className="block h-full rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          {body}
        </Link>
      ) : (
        body
      )}
    </div>
  );
}

export function DashboardPage() {
  const { hasPermission } = useAuth();
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const { symbol } = useCurrency();
  const itemsQuery = useQuery({
    queryKey: ["items", "dashboard-summary"],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
  });

  const lowStockQuery = useQuery({
    queryKey: ["items", "low-stock", "dashboard"],
    queryFn: () =>
      apiRequest<PaginatedResponse<LowStockRow>>("/inventory/low-stock?page=1&page_size=10"),
  });
  const lowStockSummaryQuery = useQuery({
    queryKey: ["items", "low-stock", "summary"],
    queryFn: () => apiRequest<LowStockSummary>("/inventory/low-stock/summary"),
  });
  const lowSummary = lowStockSummaryQuery.data;
  const batchSummaryQuery = useQuery({
    queryKey: ["items", "batches", "summary"],
    queryFn: () => apiRequest<BatchSummaryCounts>("/inventory/batches/summary"),
  });
  const batchSummary = batchSummaryQuery.data;
  const allBranches = getActiveBranch() === ALL_BRANCHES;

  const movementsQuery = useQuery({
    queryKey: ["movements", "dashboard-recent"],
    queryFn: () =>
      apiRequest<PaginatedResponse<StockMovement>>("/movements?page=1&page_size=8"),
  });

  const showShipments = !isHiddenModulePath("/shipments");
  const showManufactured = !isHiddenModulePath("/modules");

  const shipmentsQuery = useQuery({
    queryKey: ["shipments", "dashboard-summary"],
    queryFn: () => apiRequest<ShipmentSummary[]>("/shipments"),
    enabled: showShipments,
  });

  const posQuery = useQuery({
    queryKey: ["purchase-orders", "dashboard-summary"],
    queryFn: () => apiRequest<PurchaseOrderSummary[]>("/purchase-orders"),
  });

  const renewalsQuery = useQuery({
    queryKey: ["service-subscriptions", "dashboard-due"],
    queryFn: () =>
      apiRequest<ServiceSubscription[]>("/service-subscriptions?due_within_days=30"),
  });

  const items = itemsQuery.data?.items ?? [];
  const totalTypes = itemsQuery.data?.total ?? 0;

  const sumByType = (type: string) =>
    items
      .filter((i) => i.item_type === type)
      .reduce((acc, i) => acc + Number(i.total_available), 0);

  const totalInventoryValue = items.reduce(
    (acc, i) => acc + Number(i.total_stock_value || 0),
    0
  );

  const shipments = shipmentsQuery.data ?? [];
  const openPOs = (posQuery.data ?? []).filter(
    (p) => p.status === "ordered" || p.status === "partially_received"
  );
  const countShipStatus = (statuses: string[]) =>
    shipments.filter((s) => statuses.includes(s.status)).length;
  const pendingShipments = shipments
    .filter((s) =>
      ["prepared", "dispatched", "in_transit", "out_for_delivery"].includes(s.status)
    )
    .slice(0, 6);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Dashboard</h1>
      </div>

      {/* 8 grid slots: stock value spans 2, so rows always fill (2/3/4/8 columns). */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-8">
        <StatCard
          className="col-span-2"
          label="Loose Stock Value"
          hint={
            canSeeCosts
              ? "On-hand quantity × warehouse average cost, summed over all warehouses"
              : "Hidden: your role cannot see cost prices (costs:read)"
          }
          value={canSeeCosts ? formatCurrency(totalInventoryValue, symbol) : "—"}
          icon={Wallet}
        />
        <StatCard
          label="Catalogue Item Types"
          hint="Number of active (non-archived) items in the catalogue"
          value={formatNumber(totalTypes)}
          icon={Package}
          to="/inventory"
        />
        <StatCard
          label="Units in Stock"
          hint="Available units (on hand − reserved − expired) of all items except services"
          value={formatNumber(
            items
              .filter((i) => i.item_type !== "service")
              .reduce((acc, i) => acc + Number(i.total_available), 0)
          )}
          icon={Boxes}
        />
        <StatCard
          label="Factory Modules"
          hint="Available units of all factory-made module items"
          value={formatNumber(sumByType("factory_module"))}
          icon={Boxes}
        />
        {showManufactured && (
          <>
            <StatCard
              label="Custom Modules"
              hint="Available units of all custom module items"
              value={formatNumber(sumByType("custom_module"))}
              icon={Boxes}
            />
            <StatCard
              label="Finished Machines"
              hint="Available units of all finished product / machine items"
              value={formatNumber(sumByType("finished_device"))}
              icon={Smartphone}
            />
          </>
        )}
        <StatCard
          label="Service Items"
          hint="Number of service items in the catalogue"
          value={formatNumber(items.filter((i) => i.item_type === "service").length)}
          icon={Briefcase}
          to="/services"
        />
      </div>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
        <StatCard
          size="sm"
          label="Open POs (On Order)"
          hint="Purchase orders that are ordered or partially received"
          value={formatNumber(openPOs.length)}
          to="/purchase-orders"
        />
        <StatCard
          size="sm"
          label="Items to Reorder"
          hint={
            allBranches
              ? `At or below their reorder level in one branch or more (${lowSummary?.rows ?? 0} item and branch pairs)`
              : "At or below their reorder level"
          }
          value={lowSummary ? formatNumber(lowSummary.items) : "—"}
          to={
            hasPermission("purchase_orders:read")
              ? "/purchase-orders?tab=reorder"
              : "/inventory?stock_status=low_stock"
          }
        />
        <StatCard
          size="sm"
          label="Items Below Zero"
          hint="Sold before the stock was entered"
          value={lowSummary ? formatNumber(lowSummary.negative) : "—"}
          to="/inventory?stock_status=negative"
        />
        <StatCard
          size="sm"
          label="Expired / Expiring Batches"
          hint={`Batches with stock that are expired, and batches that expire within ${batchSummary?.near_expiry_days ?? 30} days`}
          value={
            batchSummary
              ? `${formatNumber(batchSummary.expired)} / ${formatNumber(batchSummary.soon)}`
              : "—"
          }
          to="/expiry-dates"
        />
        {showShipments && (
          <>
            <StatCard
              size="sm"
              label="Total Shipments"
              value={formatNumber(shipments.length)}
              to="/shipments"
            />
            <StatCard size="sm" label="Prepared" value={formatNumber(countShipStatus(["prepared"]))} />
            <StatCard
              size="sm"
              label="In Transit"
              hint="Dispatched, in transit or out for delivery"
              value={formatNumber(countShipStatus(["dispatched", "in_transit", "out_for_delivery"]))}
            />
            <StatCard
              size="sm"
              label="Delivered"
              value={formatNumber(countShipStatus(["delivered"]))}
            />
            <StatCard size="sm" label="Returned" value={formatNumber(countShipStatus(["returned"]))} />
          </>
        )}
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-x-4 gap-y-2 space-y-0">
            <div className="min-w-0 space-y-1.5">
              <CardTitle className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-amber-600" />
                Low-Stock Alerts
              </CardTitle>
            </div>
            {hasPermission("purchase_orders:write") && (
              <Link
                to="/purchase-orders?tab=reorder"
                className="text-xs font-medium text-primary hover:underline"
              >
                Reorder →
              </Link>
            )}
          </CardHeader>
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Item</TableHead>
                  {allBranches && <TableHead>Branch</TableHead>}
                  <TableHead className="text-right">Available</TableHead>
                  <TableHead className="text-right">Reorder at</TableHead>
                  <TableHead>Status</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(lowStockQuery.data?.items ?? []).length === 0 ? (
                  <TableRow>
                    <TableCell
                      colSpan={allBranches ? 5 : 4}
                      className="py-6 text-center text-muted-foreground"
                    >
                      {lowStockQuery.isError
                        ? lowStockQuery.error.message
                        : lowStockQuery.isLoading
                          ? "Loading..."
                          : "No low-stock alerts."}
                    </TableCell>
                  </TableRow>
                ) : (
                  lowStockQuery.data?.items.map((item) => (
                    <TableRow key={`${item.item_id}:${item.branch_id}`}>
                      <TableCell>
                        <Link to={`/inventory/${item.item_id}`} className="font-medium hover:underline">
                          {item.name}
                        </Link>
                        <div className="font-mono text-xs text-muted-foreground">{item.sku}</div>
                      </TableCell>
                      {allBranches && (
                        <TableCell className="font-mono text-xs" title={item.branch_name}>
                          {item.branch_code}
                        </TableCell>
                      )}
                      <TableCell
                        className={cn(
                          "text-right font-mono",
                          Number(item.available) < 0 && "text-destructive"
                        )}
                      >
                        {formatNumber(item.available)} {item.unit_of_measure}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {formatNumber(item.reorder_level)}
                      </TableCell>
                      <TableCell>
                        <StockStatusBadge status={item.status} />
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </CardContent>
        </Card>

        {showShipments && (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Truck className="h-4 w-4" />
                Pending &amp; Active Deliveries
              </CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Shipment</TableHead>
                    <TableHead>Recipient</TableHead>
                    <TableHead>Location</TableHead>
                    <TableHead>Status</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {pendingShipments.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={4} className="py-6 text-center text-muted-foreground">
                        No pending deliveries.
                      </TableCell>
                    </TableRow>
                  ) : (
                    pendingShipments.map((sh) => (
                      <TableRow key={sh.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          <Link to={`/shipments/${sh.id}`} className="text-primary hover:underline">
                            {sh.shipment_code}
                          </Link>
                        </TableCell>
                        <TableCell className="text-sm">{sh.snap_recipient_name}</TableCell>
                        <TableCell className="text-xs text-muted-foreground">
                          {sh.current_location ?? `${sh.snap_city}, ${sh.snap_country}`}
                        </TableCell>
                        <TableCell>
                          <Badge variant={shipmentStatusVariant(sh.status)} className="capitalize">
                            {sh.status.replace(/_/g, " ")}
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
      </div>

      <Card>
        <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-x-4 gap-y-2 space-y-0">
          <div className="min-w-0 space-y-1.5">
            <CardTitle className="flex items-center gap-2 leading-snug">
              <CalendarClock className="h-4 w-4 shrink-0 text-primary" />
              Upcoming Service Renewals (Next 30 Days &amp; Overdue)
            </CardTitle>
          </div>
          <Link to="/services" className="text-xs font-medium text-primary hover:underline">
            Manage Renewals →
          </Link>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Service</TableHead>
                <TableHead>Client / Vendor</TableHead>
                <TableHead>Period</TableHead>
                <TableHead>Due Date</TableHead>
                <TableHead>Status</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(renewalsQuery.data ?? []).length === 0 ? (
                <TableRow>
                  <TableCell colSpan={5} className="py-6 text-center text-muted-foreground">
                    No service renewals due within 30 days.
                  </TableCell>
                </TableRow>
              ) : (
                renewalsQuery.data?.slice(0, 6).map((sub) => (
                  <TableRow key={sub.id}>
                    <TableCell>
                      <div className="font-medium">{sub.service_name}</div>
                      <div className="flex flex-wrap items-center gap-1 font-mono text-xs text-muted-foreground">
                        <span>{sub.subscription_code}</span>
                        {sub.reference_label && (
                          <>
                            <span>•</span>
                            <SpecValue value={sub.reference_label} />
                          </>
                        )}
                      </div>
                    </TableCell>
                    <TableCell className="text-sm">{sub.party_name}</TableCell>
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

      <Card>
        <CardHeader>
          <CardTitle>Recent Inventory Movements</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Item</TableHead>
                <TableHead>Type</TableHead>
                <TableHead className="text-right">Delta</TableHead>
                <TableHead>User</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(movementsQuery.data?.items ?? []).length === 0 ? (
                <TableRow>
                  <TableCell colSpan={4} className="py-6 text-center text-muted-foreground">
                    No recent movements.
                  </TableCell>
                </TableRow>
              ) : (
                movementsQuery.data?.items.map((m) => (
                  <TableRow key={m.id}>
                    <TableCell>
                      <Link to={`/inventory/${m.item_id}`} className="font-medium hover:underline">
                        {m.item_sku}
                      </Link>
                      <div className="text-xs text-muted-foreground">
                        {new Date(m.created_at).toLocaleString()}
                      </div>
                    </TableCell>
                    <TableCell>
                      <Badge variant="outline">{m.movement_type}</Badge>
                    </TableCell>
                    <TableCell className="text-right font-mono">
                      {Number(m.quantity_delta) > 0
                        ? `+${formatNumber(m.quantity_delta)}`
                        : formatNumber(m.quantity_delta)}
                    </TableCell>
                    <TableCell className="text-xs">{m.performed_by_username}</TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
