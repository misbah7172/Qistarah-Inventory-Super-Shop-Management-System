import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Plus, Search, ShoppingCart, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { BranchBadge } from "@/components/common/BranchBadge";
import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/features/auth/useAuth";
import { ReorderLevelsGrid } from "@/features/inventory/ReorderLevels";
import { ApiError, apiRequest } from "@/lib/api";
import { resolveWriteBranch } from "@/lib/branch";
import { useCanSeeCosts } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import { priceInUnit, type LineUnit } from "@/lib/units";
import type { PurchaseOrderSummary, ReorderSuggestion } from "@/types/api";

export function poStatusVariant(
  status: string
): "default" | "secondary" | "success" | "warning" | "destructive" | "outline" {
  switch (status) {
    case "received":
      return "success";
    case "partially_received":
      return "warning";
    case "ordered":
      return "default";
    case "cancelled":
      return "destructive";
    case "draft":
    default:
      return "secondary";
  }
}

const TABS = ["orders", "reorder", "levels"];
const ROWS_STEP = 100;

const rowKey = (s: ReorderSuggestion) => `${s.item_id}:${s.branch_id}`;
const supplierKey = (s: ReorderSuggestion) => (s.supplier ?? "").trim().toLowerCase();
const suggestionUnit = (s: ReorderSuggestion): LineUnit =>
  s.unit_code && s.unit_factor ? { unit_code: s.unit_code, unit_factor: s.unit_factor } : null;

/** "2 carton (24 pcs)", or "24 pcs" for an item bought in its base unit. */
function suggestedText(s: ReorderSuggestion): string {
  const pieces = `${formatNumber(s.suggested_order_qty)} ${s.unit_of_measure}`;
  return s.packs && s.unit_code ? `${formatNumber(s.packs)} ${s.unit_code} (${pieces})` : pieces;
}

export function PurchaseOrdersListPage() {
  const navigate = useNavigate();
  const { hasPermission, defaultBranchId } = useAuth();
  const canSeeCosts = useCanSeeCosts();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canWrite = hasPermission("purchase_orders:write");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get("tab") ?? "";
  const tab = TABS.includes(tabParam) ? tabParam : "orders";
  // Ticks the user changed; a row starts ticked unless it is on a draft order already.
  const [ticks, setTicks] = useState<Record<string, boolean>>({});
  const [supplierFilter, setSupplierFilter] = useState<string | null>(null);
  const [rowsShown, setRowsShown] = useState(ROWS_STEP);
  const [deleteTarget, setDeleteTarget] = useState<PurchaseOrderSummary | null>(null);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);

  const posQuery = useQuery({
    queryKey: ["purchase-orders", { search, statusFilter }],
    queryFn: () => {
      const p = new URLSearchParams();
      if (search.trim()) p.set("search", search.trim());
      if (statusFilter) p.set("status_filter", statusFilter);
      return apiRequest<PurchaseOrderSummary[]>(`/purchase-orders?${p.toString()}`);
    },
  });

  const reorderQuery = useQuery({
    queryKey: ["items", "reorder-suggestions"],
    queryFn: () => apiRequest<ReorderSuggestion[]>("/purchase-orders/reorder-suggestions"),
  });

  const deleteDraftMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/purchase-orders/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteTarget(null);
      setDeleteErr(null);
      queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
    },
    onError: (err) => setDeleteErr(err.message),
  });

  const suggestions = reorderQuery.data ?? [];
  const suppliers = [
    ...new Map(suggestions.map((s) => [supplierKey(s), s.supplier?.trim() ?? ""])).entries(),
  ].sort((a, b) => a[1].localeCompare(b[1]));
  const filtered = suggestions.filter(
    (s) => supplierFilter === null || supplierKey(s) === supplierFilter
  );
  const shown = filtered.slice(0, rowsShown);
  const isTicked = (s: ReorderSuggestion) => ticks[rowKey(s)] ?? Number(s.in_draft) === 0;
  const picked = shown.filter(isTicked);
  const writeBranchId = resolveWriteBranch(defaultBranchId);
  // An order goes to one supplier and one branch.
  const orderProblem = !writeBranchId
    ? "Select one branch at the top to create an order."
    : picked.length === 0
      ? "Tick the items to order."
      : new Set(picked.map(supplierKey)).size > 1
        ? "Choose one supplier: an order goes to one supplier."
        : null;

  const handleCreateFromLowStock = () => {
    navigate("/purchase-orders/new", {
      state: {
        prefillLines: picked.map((s) => {
          const unit = suggestionUnit(s);
          return {
            item_id: s.item_id,
            item_sku: s.sku,
            item_name: s.name,
            unit_of_measure: s.unit_of_measure,
            quantity_ordered: formatNumber(unit && s.packs ? s.packs : s.suggested_order_qty),
            unit_cost: priceInUnit(s.unit_cost, null, unit),
            unit,
          };
        }),
        supplierName: picked[0]?.supplier ?? "",
      },
    });
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Purchase Orders</h1>
        </div>
        {canWrite && (
          <Link to="/purchase-orders/new">
            <Button>
              <Plus className="h-4 w-4" />
              New Purchase Order
            </Button>
          </Link>
        )}
      </div>

      <Tabs
        value={tab}
        onValueChange={(next) =>
          setSearchParams(next === "orders" ? {} : { tab: next }, { replace: true })
        }
      >
        <TabsList>
          <TabsTrigger value="orders">Purchase Orders</TabsTrigger>
          <TabsTrigger value="reorder" className="gap-1.5">
            <span>Low-Stock Reorder</span>
            {suggestions.length > 0 && (
              <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                {suggestions.length}
              </Badge>
            )}
          </TabsTrigger>
          {hasPermission("items:read") && (
            <TabsTrigger value="levels">
              {hasPermission("items:write") ? "Edit Levels" : "Reorder Levels"}
            </TabsTrigger>
          )}
        </TabsList>

        <TabsContent value="orders" className="space-y-4">
          <Card>
            <CardContent className="pt-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="relative sm:col-span-2">
                  <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
                  <Input
                    className="pl-9"
                    placeholder="Search PO #, supplier, or quote ref..."
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                </div>
                <Select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                  <option value="">All Statuses</option>
                  <option value="draft">Draft</option>
                  <option value="ordered">Ordered</option>
                  <option value="partially_received">Partially Received</option>
                  <option value="received">Received</option>
                  <option value="cancelled">Cancelled</option>
                </Select>
              </div>
            </CardContent>
          </Card>

          {posQuery.isError && <Alert variant="destructive">{posQuery.error.message}</Alert>}

          <Card>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>PO #</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Supplier</TableHead>
                    <TableHead>Destination</TableHead>
                    <TableHead>Order Date</TableHead>
                    <TableHead>Expected</TableHead>
                    <TableHead className="text-right">Received / Ordered</TableHead>
                    <TableHead className="text-right">Total Cost</TableHead>
                    <TableHead className="text-right">Advance</TableHead>
                    <TableHead className="text-right">Due</TableHead>
                    <TableHead className="text-right">Action</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {posQuery.isLoading && (
                    <TableRow>
                      <TableCell colSpan={11} className="py-8 text-center text-muted-foreground">
                        Loading purchase orders...
                      </TableCell>
                    </TableRow>
                  )}
                  {!posQuery.isLoading && (posQuery.data ?? []).length === 0 && (
                    <TableRow>
                      <TableCell colSpan={11} className="py-8 text-center text-muted-foreground">
                        No purchase orders found.
                      </TableCell>
                    </TableRow>
                  )}
                  {(posQuery.data ?? []).map((po) => (
                    <TableRow key={po.id}>
                      <TableCell className="font-mono text-xs font-semibold">
                        <Link to={`/purchase-orders/${po.id}`} className="text-primary hover:underline">
                          {po.po_number}
                        </Link>
                        <BranchBadge code={po.branch_code} />
                      </TableCell>
                      <TableCell>
                        <Badge variant={poStatusVariant(po.status)} className="capitalize">
                          {po.status.replace(/_/g, " ")}
                        </Badge>
                      </TableCell>
                      <TableCell className="font-medium">{po.supplier_name}</TableCell>
                      <TableCell className="font-mono text-xs">
                        {po.destination_location_code}
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {po.order_date ?? "—"}
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {po.expected_date ?? "—"}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatNumber(po.total_received_qty)} / {formatNumber(po.total_ordered_qty)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs font-medium">
                        {formatCurrency(po.total_cost, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {Number(po.advance_paid) > 0
                          ? formatCurrency(
                              Number(po.advance_paid) - Number(po.advance_refunded),
                              symbol
                            )
                          : "—"}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs font-medium">
                        {po.status === "cancelled" ? "—" : formatCurrency(po.amount_due, symbol)}
                      </TableCell>
                      <TableCell className="text-right">
                        <div className="inline-flex items-center gap-1">
                          <Link to={`/purchase-orders/${po.id}`}>
                            <Button size="sm" variant="outline">
                              Open
                            </Button>
                          </Link>
                          {canWrite && po.status === "draft" && (
                            <Button
                              size="sm"
                              variant="ghost"
                              className="text-destructive hover:text-destructive"
                              onClick={() => {
                                setDeleteErr(null);
                                setDeleteTarget(po);
                              }}
                              title="Delete draft PO"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="reorder" className="space-y-4">
          <Card>
            <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle className="flex items-center gap-2">
                  <AlertTriangle className="h-4 w-4 text-amber-500" />
                  Low-Stock Reorder Suggestions
                </CardTitle>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Select
                  className="w-56"
                  aria-label="Supplier"
                  value={supplierFilter === null ? "all" : `s:${supplierFilter}`}
                  onChange={(e) => {
                    const v = e.target.value;
                    setSupplierFilter(v === "all" ? null : v.slice(2));
                    setRowsShown(ROWS_STEP);
                  }}
                >
                  <option value="all">All suppliers</option>
                  {suppliers.map(([key, name]) => (
                    <option key={key} value={`s:${key}`}>
                      {name || "No supplier"}
                    </option>
                  ))}
                </Select>
                {canWrite && suggestions.length > 0 && (
                  <Button
                    size="sm"
                    disabled={orderProblem !== null}
                    onClick={handleCreateFromLowStock}
                  >
                    <ShoppingCart className="h-3.5 w-3.5" />
                    Create PO ({picked.length} {picked.length === 1 ? "item" : "items"})
                  </Button>
                )}
              </div>
            </CardHeader>
            {canWrite && suggestions.length > 0 && orderProblem && (
              <p className="px-4 pb-3 text-xs text-muted-foreground">{orderProblem}</p>
            )}
            {reorderQuery.isError && (
              <Alert variant="destructive">{reorderQuery.error.message}</Alert>
            )}
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    {canWrite && <TableHead className="w-10" />}
                    <TableHead>SKU / Name</TableHead>
                    {!writeBranchId && <TableHead>Branch</TableHead>}
                    <TableHead>Supplier</TableHead>
                    <TableHead className="text-right">Available</TableHead>
                    <TableHead className="text-right">On Order</TableHead>
                    <TableHead className="text-right">In Transit</TableHead>
                    <TableHead className="text-right">In Draft</TableHead>
                    <TableHead className="text-right">Reorder At</TableHead>
                    <TableHead className="text-right">Suggested Order</TableHead>
                    {canSeeCosts && <TableHead className="text-right">Est. Cost</TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {shown.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={11} className="py-8 text-center text-muted-foreground">
                        {reorderQuery.isLoading
                          ? "Loading..."
                          : "Nothing to reorder: stock, open orders and incoming transfers are above the reorder levels."}
                      </TableCell>
                    </TableRow>
                  ) : (
                    shown.map((s) => (
                      <TableRow key={rowKey(s)}>
                        {canWrite && (
                          <TableCell>
                            <input
                              type="checkbox"
                              className="h-4 w-4 rounded border-input"
                              aria-label={`Order ${s.sku}`}
                              checked={isTicked(s)}
                              onChange={(e) => {
                                const { checked } = e.target;
                                setTicks((prev) => ({ ...prev, [rowKey(s)]: checked }));
                              }}
                            />
                          </TableCell>
                        )}
                        <TableCell>
                          <Link to={`/inventory/${s.item_id}`} className="font-medium hover:underline">
                            {s.name}
                          </Link>
                          <div className="font-mono text-xs text-muted-foreground">{s.sku}</div>
                        </TableCell>
                        {!writeBranchId && (
                          <TableCell className="font-mono text-xs" title={s.branch_name}>
                            {s.branch_code}
                          </TableCell>
                        )}
                        <TableCell className="text-xs">{s.supplier ?? "—"}</TableCell>
                        <TableCell
                          className={`text-right font-mono text-xs ${
                            Number(s.available_loose) <= 0 ? "text-destructive" : ""
                          }`}
                        >
                          {formatNumber(s.available_loose)} {s.unit_of_measure}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {formatNumber(s.on_order)}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {formatNumber(s.in_transit)}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {Number(s.in_draft) > 0 ? (
                            <Badge variant="warning" title="Already on a draft purchase order">
                              {formatNumber(s.in_draft)}
                            </Badge>
                          ) : (
                            "—"
                          )}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {formatNumber(s.reorder_level)}
                        </TableCell>
                        <TableCell data-sort={s.suggested_order_qty} className="text-right font-mono text-xs font-semibold">
                          {suggestedText(s)}
                          {s.over_max && (
                            <div className="font-sans font-normal text-amber-700">
                              Above the maximum of {formatNumber(s.max_level ?? "0")}
                            </div>
                          )}
                        </TableCell>
                        {canSeeCosts && (
                          <TableCell className="text-right font-mono text-xs">
                            {formatCurrency(s.estimated_cost, symbol)}
                          </TableCell>
                        )}
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
              {filtered.length > shown.length && (
                <div className="flex items-center justify-center gap-3 p-3 text-xs text-muted-foreground">
                  Showing {shown.length} of {filtered.length}
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setRowsShown((n) => n + ROWS_STEP)}
                  >
                    Show more
                  </Button>
                </div>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        {hasPermission("items:read") && (
          <TabsContent value="levels">
            <ReorderLevelsGrid />
          </TabsContent>
        )}
      </Tabs>

      <ConfirmDeleteDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(o) => !o && setDeleteTarget(null)}
        title={`Delete Draft PO — ${deleteTarget?.po_number ?? ""}`}
        description="Delete this draft purchase order permanently?"
        error={deleteErr}
        isDeleting={deleteDraftMut.isPending}
        onConfirm={() => deleteTarget && deleteDraftMut.mutate(deleteTarget.id)}
      />
    </div>
  );
}
