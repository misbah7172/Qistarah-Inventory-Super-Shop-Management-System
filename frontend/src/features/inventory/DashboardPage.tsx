import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Banknote,
  Landmark,
  Smartphone,
  Truck,
  Wallet,
} from "lucide-react";
import type { ComponentType } from "react";
import { Link } from "react-router-dom";

import { formatCurrency, formatNumber, StockStatusBadge } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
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
import { shipmentStatusVariant } from "@/features/shipments/ShipmentsListPage";
import { isHiddenModulePath } from "@/lib/modules";
import { apiRequest } from "@/lib/api";
import { ALL_BRANCHES, getActiveBranch } from "@/lib/branch";
import { COSTS_PERMISSION } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import { cn } from "@/lib/utils";
import type {
  BatchSummaryCounts,
  DashboardSummary,
  LowStockRow,
  LowStockSummary,
  PaginatedResponse,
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

const SHARED_ACCOUNTS =
  "What this branch received and paid. An account that branches share has another balance; choose All branches to see it";

export function DashboardPage() {
  const { hasPermission } = useAuth();
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const { symbol } = useCurrency();
  const summaryQuery = useQuery({
    queryKey: ["items", "dashboard-summary"],
    queryFn: () => apiRequest<DashboardSummary>("/dashboard/summary"),
  });
  const figures = summaryQuery.data;
  const money = figures?.money;
  const sales = figures?.sales_today;
  const debts = figures?.debts;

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
  const moneyPage = hasPermission("banking:read") ? "/banking" : undefined;

  const movementsQuery = useQuery({
    queryKey: ["movements", "dashboard-recent"],
    queryFn: () =>
      apiRequest<PaginatedResponse<StockMovement>>("/movements?page=1&page_size=8"),
  });

  const showShipments = !isHiddenModulePath("/shipments");

  const shipmentsQuery = useQuery({
    queryKey: ["shipments", "dashboard-summary"],
    queryFn: () => apiRequest<ShipmentSummary[]>("/shipments"),
    enabled: showShipments,
  });

  const shipments = shipmentsQuery.data ?? [];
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

      {summaryQuery.isError && <Alert variant="destructive">{summaryQuery.error.message}</Alert>}

      {money && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
          <StatCard
            className="col-span-2 sm:col-span-3 lg:col-span-2"
            label={money.is_company ? "Total money in all accounts" : "Total money of this branch"}
            hint={
              money.is_company
                ? "Cash in the safes and drawers, mobile wallets and bank accounts, from the ledger"
                : SHARED_ACCOUNTS
            }
            value={formatCurrency(money.total, symbol)}
            icon={Wallet}
            to={moneyPage}
          />
          <StatCard
            label="Cash"
            hint="In the safe and the cash drawers"
            value={formatCurrency(money.cash, symbol)}
            icon={Banknote}
            to={moneyPage}
          />
          <StatCard
            label="Mobile wallets"
            hint={money.is_company ? "bKash, Nagad, Rocket" : SHARED_ACCOUNTS}
            value={formatCurrency(money.mobile, symbol)}
            icon={Smartphone}
            to={moneyPage}
          />
          <StatCard
            className="col-span-2 sm:col-span-1"
            label="Bank and other accounts"
            hint={
              money.is_company
                ? "Every money account that is not a safe, a cash drawer or a mobile wallet"
                : SHARED_ACCOUNTS
            }
            value={formatCurrency(money.bank, symbol)}
            icon={Landmark}
            to={moneyPage}
          />
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {sales && (
          <StatCard
            size="sm"
            label="Sales today"
            hint={`${formatNumber(sales.invoices)} sales on ${sales.day}. Returns today: ${formatCurrency(sales.returns, symbol)}`}
            value={formatCurrency(sales.total, symbol)}
            to={hasPermission("sales:read") ? "/invoices" : undefined}
          />
        )}
        {debts && (
          <>
            <StatCard
              size="sm"
              // Below zero: credit kept from returns is more than what customers still owe.
              label={Number(debts.customers_owe) < 0 ? "We owe customers" : "Customers owe us"}
              hint="Accounts Receivable in the ledger"
              value={formatCurrency(debts.customers_owe.replace("-", ""), symbol)}
              to={hasPermission("sales:read") ? "/customers" : undefined}
            />
            <StatCard
              size="sm"
              label="We owe suppliers"
              hint="Accounts Payable in the ledger"
              value={formatCurrency(debts.we_owe, symbol)}
              to={hasPermission("payables:read") ? "/vendors" : undefined}
            />
          </>
        )}
        {canSeeCosts && (
          <StatCard
            size="sm"
            label="Stock value"
            hint="On-hand quantity × average cost, all warehouses"
            value={figures ? formatCurrency(figures.stock.stock_value, symbol) : "—"}
          />
        )}
        <StatCard
          size="sm"
          label="Units in stock"
          hint="On hand − reserved − expired"
          value={figures ? formatNumber(figures.stock.units_available) : "—"}
        />
        <StatCard
          size="sm"
          label="Products"
          hint="Active products, without services"
          value={figures ? formatNumber(figures.stock.products) : "—"}
          to="/inventory"
        />
        {figures?.open_purchase_orders != null && (
          <StatCard
            size="sm"
            label="Open purchase orders"
            hint="Ordered or partially received"
            value={formatNumber(figures.open_purchase_orders)}
            to="/purchase-orders"
          />
        )}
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
