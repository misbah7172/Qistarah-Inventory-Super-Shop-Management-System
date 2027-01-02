import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { BatchSummary } from "@/components/common/BatchPicker";
import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";

import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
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
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ReconcileResult } from "@/features/movements/ReconcileResult";
import { COSTS_PERMISSION } from "@/lib/costs";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { useServerSort } from "@/lib/tableSort";
import type {
  PaginatedResponse,
  ReconciliationResponse,
  StockMovement,
} from "@/types/api";

/** The server never reverses or deletes these on their own. */
const KEPT_MOVEMENTS = new Set<string>([
  "reversal",
  "transfer_out",
  "transfer_in",
  "transfer_shortfall",
]);

export function MovementsPage() {
  const { hasPermission } = useAuth();
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const [movementType, setMovementType] = useState("");
  const [referenceId, setReferenceId] = useState("");
  const [page, setPage] = useState(1);
  const sort = useServerSort(() => setPage(1));
  // "Where did this batch come from and go to", opened from Expiry Dates.
  const [searchParams, setSearchParams] = useSearchParams();
  const batchId = searchParams.get("batch_id") ?? "";

  const [reversing, setReversing] = useState<StockMovement | null>(null);
  const [reverseReason, setReverseReason] = useState("");
  const [deletingMovement, setDeletingMovement] = useState<StockMovement | null>(null);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);

  const movementsQuery = useQuery({
    queryKey: ["movements", { movementType, referenceId, batchId, sort: sort.param, page }],
    queryFn: () => {
      const params = new URLSearchParams();
      if (movementType) params.set("movement_type", movementType);
      if (referenceId.trim()) params.set("reference_id", referenceId.trim());
      if (batchId) params.set("batch_id", batchId);
      if (sort.param) params.set("sort", sort.param);
      params.set("page", String(page));
      params.set("page_size", "25");
      return apiRequest<PaginatedResponse<StockMovement>>(
        `/movements?${params.toString()}`
      );
    },
    placeholderData: keepPreviousData,
  });

  const reconcileQuery = useQuery({
    queryKey: ["reconcile"],
    queryFn: () => apiRequest<ReconciliationResponse>("/inventory/reconcile"),
    enabled: false,
  });

  const reverseMutation = useMutation<unknown, ApiError, { id: string; reason: string }>({
    mutationFn: ({ id, reason }) =>
      apiRequest(`/movements/${id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reason }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      setReversing(null);
      setReverseReason("");
    },
  });

  const deleteMovementMut = useMutation<void, ApiError, string>({
    mutationFn: (id) =>
      apiRequest(`/movements/${id}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["item"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      setDeletingMovement(null);
      setDeleteErr(null);
    },
    onError: (err) => setDeleteErr(err.message),
  });

  const canReverse = hasPermission("stock:reverse");
  const data = movementsQuery.data;
  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Stock Movements</h1>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => reconcileQuery.refetch()}
          disabled={reconcileQuery.isFetching}
        >
          <ShieldCheck className="h-4 w-4" />
          {reconcileQuery.isFetching ? "Verifying..." : "Verify Ledger Reconciliation"}
        </Button>
      </div>

      {reconcileQuery.isError && (
        <Alert variant="destructive">The check did not finish: {reconcileQuery.error.message}</Alert>
      )}
      {reconcileQuery.data && !reconcileQuery.isError && (
        <ReconcileResult result={reconcileQuery.data} at={reconcileQuery.dataUpdatedAt} />
      )}

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm font-medium">Filter Ledger</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Select
              value={movementType}
              onChange={(e) => {
                setMovementType(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All Movement Types</option>
              <option value="opening_balance">Opening Balance</option>
              <option value="purchase_receive">Purchase / Receiving</option>
              <option value="manual_adjust_increase">Manual Adjustment (+)</option>
              <option value="manual_adjust_decrease">Manual Adjustment (-)</option>
              <option value="defect_scrap">Defective / Scrapped</option>
              <option value="transfer_out">Transfer Out</option>
              <option value="transfer_in">Transfer In</option>
              <option value="assembly_consumption">Assembly Consumption</option>
              <option value="assembly_output">Assembly Output</option>
              <option value="disassembly_recovery">Disassembly Recovery</option>
              <option value="return_to_stock">Return to Stock</option>
              <option value="shipment_out">Shipment Out</option>
              <option value="reversal">Reversal</option>
            </Select>

            <Input
              placeholder="Filter by reference ID (PO, batch, shipment)..."
              value={referenceId}
              onChange={(e) => {
                setReferenceId(e.target.value);
                setPage(1);
              }}
            />
            {batchId && (
              <div className="flex items-center gap-2 text-sm">
                Batch {searchParams.get("batch") ?? ""}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setSearchParams({}, { replace: true });
                    setPage(1);
                  }}
                >
                  Show all
                </Button>
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="p-0">
          <Table sortable={sort}>
            <TableHeader>
              <TableRow>
                <TableHead sortKey="created_at">Timestamp</TableHead>
                <TableHead sortKey="item">Item</TableHead>
                <TableHead sortKey="movement_type">Type</TableHead>
                <TableHead sortKey="location">Location</TableHead>
                <TableHead sortKey="quantity" className="text-right">Delta</TableHead>
                {canSeeCosts && (
                  <TableHead sortKey="unit_cost" className="text-right">Unit Cost</TableHead>
                )}
                {canSeeCosts && (
                  <TableHead sortKey="total_cost" className="text-right">Value</TableHead>
                )}
                <TableHead sortKey="reference">Reference / Notes</TableHead>
                <TableHead sortKey="user">User</TableHead>
                {canReverse && <TableHead className="text-right">Action</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {movementsQuery.isLoading && (
                <TableRow>
                  <TableCell colSpan={canSeeCosts ? 10 : 8} className="py-8 text-center text-muted-foreground">
                    Loading movements...
                  </TableCell>
                </TableRow>
              )}
              {!movementsQuery.isLoading && data && data.items.length === 0 && (
                <TableRow>
                  <TableCell colSpan={canSeeCosts ? 10 : 8} className="py-8 text-center text-muted-foreground">
                    No stock movements recorded yet.
                  </TableCell>
                </TableRow>
              )}
              {data?.items.map((m) => (
                <TableRow key={m.id}>
                  <TableCell className="text-xs text-muted-foreground">
                    {new Date(m.created_at).toLocaleString()}
                  </TableCell>
                  <TableCell>
                    <Link to={`/inventory/${m.item_id}`} className="font-medium hover:underline">
                      {m.item_sku}
                    </Link>
                    <div className="text-xs text-muted-foreground">{m.item_name}</div>
                    <BatchSummary batches={m.batches} unit={m.unit_of_measure} />
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline">{m.movement_type}</Badge>
                  </TableCell>
                  <TableCell className="font-mono text-xs">{m.location_code}</TableCell>
                  <TableCell className="text-right font-mono text-sm">
                    {Number(m.quantity_delta) > 0
                      ? `+${formatNumber(m.quantity_delta)}`
                      : formatNumber(m.quantity_delta)}{" "}
                    {m.unit_of_measure}
                  </TableCell>
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono text-xs text-muted-foreground">
                      {formatCurrency(m.unit_cost, symbol)}
                    </TableCell>
                  )}
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono text-xs">
                      {formatCurrency(m.total_cost, symbol)}
                    </TableCell>
                  )}
                  <TableCell className="max-w-[260px] truncate text-sm text-muted-foreground">
                    {[m.reference_id, m.reason].filter(Boolean).join(" — ") || "—"}
                  </TableCell>
                  <TableCell className="text-xs">{m.performed_by_username}</TableCell>
                  {canReverse && (
                    <TableCell className="text-right">
                      <div className="inline-flex items-center gap-1">
                        {!KEPT_MOVEMENTS.has(m.movement_type) && (
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => {
                              setReversing(m);
                              setReverseReason("");
                            }}
                            title="Reverse movement"
                          >
                            <RotateCcw className="h-3.5 w-3.5" />
                          </Button>
                        )}
                        {!KEPT_MOVEMENTS.has(m.movement_type) && (
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-destructive hover:text-destructive"
                            onClick={() => {
                              setDeleteErr(null);
                              setDeletingMovement(m);
                            }}
                            title="Delete movement & revert balance"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        )}
                      </div>
                    </TableCell>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {data && data.total > data.page_size && (
        <div className="flex items-center justify-between text-sm text-muted-foreground">
          <span>
            Page {data.page} of {totalPages} ({data.total} entries)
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

      <Dialog open={Boolean(reversing)} onOpenChange={(o) => !o && setReversing(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse Stock Movement</DialogTitle>
            <DialogDescription>
              Historical records are never deleted. This will create an offsetting reversal entry.
            </DialogDescription>
          </DialogHeader>
          {reverseMutation.isError && (
            <Alert variant="destructive">{reverseMutation.error.message}</Alert>
          )}
          <div className="space-y-2">
            <Label htmlFor="rev-reason">Reversal Reason *</Label>
            <Textarea
              id="rev-reason"
              value={reverseReason}
              onChange={(e) => setReverseReason(e.target.value)}
              placeholder="Explain why this movement is being reversed..."
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setReversing(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={reverseReason.trim().length < 3 || reverseMutation.isPending}
              onClick={() =>
                reversing &&
                reverseMutation.mutate({ id: reversing.id, reason: reverseReason.trim() })
              }
            >
              {reverseMutation.isPending ? "Reversing..." : "Confirm Reversal"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={Boolean(deletingMovement)}
        onOpenChange={(o) => {
          if (!o) {
            setDeletingMovement(null);
            setDeleteErr(null);
          }
        }}
        title={`Delete Stock Movement — ${deletingMovement?.item_sku ?? ""}`}
        description={`Delete this ${deletingMovement?.movement_type ?? ""} entry (${deletingMovement ? formatNumber(deletingMovement.quantity_delta) : ""} ${deletingMovement?.unit_of_measure ?? ""}) and revert its balance change? Movements tied to active batches or shipments cannot be deleted directly.`}
        error={deleteErr}
        isDeleting={deleteMovementMut.isPending}
        onConfirm={() => deletingMovement && deleteMovementMut.mutate(deletingMovement.id)}
      />
    </div>
  );
}
