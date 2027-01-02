import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { CalendarX2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { BatchStatusBadge } from "@/components/common/BatchPicker";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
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
import { apiRequest } from "@/lib/api";
import { daysLeftText } from "@/lib/batches";
import { ALL_BRANCHES, getActiveBranch, resolveWriteBranch, useOnBranchSwitch } from "@/lib/branch";
import { COSTS_PERMISSION } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import { useServerSort } from "@/lib/tableSort";
import type { BatchStock, BatchSummaryCounts, PaginatedResponse } from "@/types/api";

/** Value of the select -> statuses of the API. */
const FILTERS: Record<string, { label: string; statuses: string[] }> = {
  due: { label: "Expired and expiring soon", statuses: ["expired", "soon"] },
  expired: { label: "Expired", statuses: ["expired"] },
  soon: { label: "Expires soon", statuses: ["soon"] },
  ok: { label: "OK", statuses: ["ok"] },
  no_date: { label: "No date", statuses: ["no_date"] },
  all: { label: "All batches with stock", statuses: [] },
};
const PAGE_SIZE = 50;

/** The write-off form of Stock Adjustments, filled in with one expired batch. */
function writeOffUrl(b: BatchStock): string {
  const params = new URLSearchParams({
    reason: "expiry",
    item: b.item_id,
    location: b.location_id,
    batch: b.batch_id,
    quantity: b.quantity,
  });
  return `/stock-adjustments?${params.toString()}`;
}

export function ExpiryDatesPage() {
  const { hasPermission, defaultBranchId } = useAuth();
  const { symbol } = useCurrency();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const canWriteOff = hasPermission("stock:adjust_request");
  const canSeeMovements = hasPermission("movements:read");
  const writeBranch = resolveWriteBranch(defaultBranchId);
  const allBranches = getActiveBranch() === ALL_BRANCHES;

  const status = searchParams.get("status") ?? "due";
  const filter = FILTERS[status] ?? FILTERS.due;
  const search = searchParams.get("search") ?? "";
  const [typed, setTyped] = useState(search);
  const [page, setPage] = useState(1);
  const sort = useServerSort(() => setPage(1));
  useOnBranchSwitch(() => setPage(1));
  const setParam = (key: string, value: string) => {
    setPage(1);
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true }
    );
  };
  useEffect(() => {
    if (typed.trim() === search) return;
    const timer = window.setTimeout(() => setParam("search", typed.trim()), 300);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed, search]);

  const listQuery = useQuery({
    queryKey: ["items", "batches", "list", filter.statuses, search, sort.param, page],
    queryFn: () => {
      const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
      filter.statuses.forEach((s) => params.append("status", s));
      if (search) params.set("search", search);
      if (sort.param) params.set("sort", sort.param);
      return apiRequest<PaginatedResponse<BatchStock>>(`/inventory/batches?${params.toString()}`);
    },
    placeholderData: keepPreviousData,
  });
  const summaryQuery = useQuery({
    queryKey: ["items", "batches", "summary"],
    queryFn: () => apiRequest<BatchSummaryCounts>("/inventory/batches/summary"),
  });
  const summary = summaryQuery.data;
  const rows = listQuery.data?.items ?? [];
  const total = listQuery.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const columns = 7 + (allBranches ? 1 : 0) + (canSeeCosts ? 1 : 0);

  return (
    <div className="space-y-4">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <CalendarX2 className="h-5 w-5" />
          Expiry Dates
        </h1>
        {summary && (
          <p className="text-sm text-muted-foreground">
            {formatNumber(summary.expired)} expired, {formatNumber(summary.soon)} expiring within{" "}
            {summary.near_expiry_days} days. Expired goods cannot be sold.
          </p>
        )}
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <Select
          aria-label="Show"
          value={status in FILTERS ? status : "due"}
          onChange={(e) => setParam("status", e.target.value)}
        >
          {Object.entries(FILTERS).map(([key, f]) => (
            <option key={key} value={key}>
              {f.label}
            </option>
          ))}
        </Select>
        <Input
          className="sm:col-span-2"
          maxLength={160}
          placeholder="Search SKU, name or batch number..."
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
      </div>

      {listQuery.isError && <Alert variant="destructive">{listQuery.error.message}</Alert>}

      <Card>
        <CardContent className="p-0">
          <Table sortable={sort}>
            <TableHeader>
              <TableRow>
                <TableHead sortKey="item">Item</TableHead>
                <TableHead sortKey="batch">Batch</TableHead>
                {allBranches && <TableHead sortKey="branch">Branch</TableHead>}
                <TableHead sortKey="location">Location</TableHead>
                <TableHead sortKey="expiry_date">Expiry date</TableHead>
                <TableHead>Status</TableHead>
                <TableHead sortKey="quantity" className="text-right">Quantity</TableHead>
                {canSeeCosts && <TableHead sortKey="stock_value" className="text-right">Value</TableHead>}
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.length === 0 && !listQuery.isError && (
                <TableRow>
                  <TableCell colSpan={columns} className="py-8 text-center text-muted-foreground">
                    {listQuery.isLoading ? "Loading batches..." : "No batches to show."}
                  </TableCell>
                </TableRow>
              )}
              {rows.map((b) => (
                <TableRow key={`${b.batch_id}-${b.location_id}`}>
                  <TableCell>
                    <Link to={`/inventory/${b.item_id}`} className="font-medium hover:underline">
                      {b.item_name}
                    </Link>
                    <div className="font-mono text-xs text-muted-foreground">{b.item_sku}</div>
                  </TableCell>
                  <TableCell className="font-mono text-xs">{b.batch_no}</TableCell>
                  {allBranches && (
                    <TableCell className="font-mono text-xs">{b.branch_code}</TableCell>
                  )}
                  <TableCell className="font-mono text-xs" title={b.location_name}>
                    {b.location_code}
                  </TableCell>
                  <TableCell className="text-xs">
                    {b.expiry_date ?? "—"}
                    {b.days_left !== null && (
                      <div className="text-muted-foreground">{daysLeftText(b.days_left)}</div>
                    )}
                  </TableCell>
                  <TableCell>
                    <BatchStatusBadge status={b.status} />
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {formatNumber(b.quantity)} {b.unit_of_measure}
                  </TableCell>
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono text-xs">
                      {formatCurrency(b.stock_value, symbol)}
                    </TableCell>
                  )}
                  <TableCell className="space-x-1 whitespace-nowrap text-right">
                    {canWriteOff && b.status === "expired" && b.branch_id === writeBranch && (
                      <Button size="sm" variant="outline" onClick={() => navigate(writeOffUrl(b))}>
                        Write off
                      </Button>
                    )}
                    {canSeeMovements && (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() =>
                          navigate(
                            `/movements?batch_id=${b.batch_id}&batch=${encodeURIComponent(b.batch_no)}`
                          )
                        }
                      >
                        Movements
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {total > PAGE_SIZE && (
        <div className="flex items-center justify-between text-sm text-muted-foreground">
          <span>
            Page {page} of {pages} ({formatNumber(total)} batches)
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
              disabled={page >= pages}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
