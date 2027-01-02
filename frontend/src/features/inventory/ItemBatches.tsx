import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { BatchStatusBadge } from "@/components/common/BatchPicker";
import { formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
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
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import {
  ALL_BRANCHES_PERMISSION,
  BATCHES_PERMISSION,
  CORRECT_BATCHES_PERMISSION,
  daysLeftText,
  tracksBatches,
} from "@/lib/batches";
import { resolveWriteBranch } from "@/lib/branch";
import type { BatchStock, ItemWithStock, PaginatedResponse } from "@/types/api";

const MIN_REASON = 3;
const NEW_BATCH = "new";

function refreshBatches(queryClient: QueryClient) {
  return Promise.all(
    ["items", "item", "balances", "movements", "audit-logs", "batches", "dashboard"].map((key) =>
      queryClient.invalidateQueries({ queryKey: [key] })
    )
  );
}

/** What the signed-in user may do with batches; the server checks the same. */
export function useBatchRights() {
  const { hasPermission, defaultBranchId } = useAuth();
  const canMove = hasPermission(BATCHES_PERMISSION);
  const mayCorrect = hasPermission(CORRECT_BATCHES_PERMISSION);
  const allBranches = hasPermission(ALL_BRANCHES_PERMISSION);
  const writeBranch = resolveWriteBranch(defaultBranchId);
  return {
    canMoveIn: (branchId: string) => canMove && branchId === writeBranch,
    canMoveLater: mayCorrect,
    canCorrect: mayCorrect && allBranches,
    canSwitch: mayCorrect && canMove && allBranches && hasPermission("items:write"),
  };
}

function DateInput(props: {
  id: string;
  value: string;
  max?: string;
  onChange: (value: string) => void;
}) {
  return (
    <Input
      id={props.id}
      type="date"
      min="2000-01-01"
      max={props.max ?? "2099-12-31"}
      value={props.value}
      onChange={(e) => props.onChange(e.target.value)}
    />
  );
}

function ReasonInput({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor="batch_reason">Reason *</Label>
      <Input
        id="batch_reason"
        maxLength={500}
        placeholder="Why is this changed?"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  );
}

interface BatchDialogProps {
  batch: BatchStock;
  trackBatch: boolean;
  trackExpiry: boolean;
  onClose: () => void;
}

/** Goods that were entered with the wrong batch. Stock and value stay the same. */
export function BatchMoveDialog({ batch, trackBatch, trackExpiry, onClose }: BatchDialogProps) {
  const queryClient = useQueryClient();
  const { canMoveLater } = useBatchRights();
  // Without the right to correct dates, goods with a date cannot get a later one, or none.
  const latest = canMoveLater ? null : batch.expiry_date;
  const isLater = (date: string | null) => latest !== null && (!date || date > latest);
  const [target, setTarget] = useState(NEW_BATCH);
  const [batchNo, setBatchNo] = useState("");
  const [expiry, setExpiry] = useState("");
  const [mfg, setMfg] = useState("");
  const [quantity, setQuantity] = useState(String(Number(batch.quantity)));
  const [reason, setReason] = useState("");
  // The same key for a retry of the same move: it is never done twice.
  const key = useRef(crypto.randomUUID());

  const knownQuery = useQuery({
    queryKey: ["items", "batches", batch.item_id, "known"],
    queryFn: () =>
      apiRequest<PaginatedResponse<BatchStock>>(
        `/inventory/batches?item_id=${batch.item_id}&in_stock=false&page_size=200`
      ),
  });
  const known = [
    ...new Map((knownQuery.data?.items ?? []).map((b) => [b.batch_id, b])).values(),
  ].filter((b) => b.batch_id !== batch.batch_id && !b.is_placeholder);

  const mut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest("/inventory/batches/move", {
        method: "POST",
        headers: { "Idempotency-Key": key.current },
        body: JSON.stringify({
          location_id: batch.location_id,
          from_batch_id: batch.batch_id,
          quantity,
          reason: reason.trim(),
          to:
            target !== NEW_BATCH
              ? { batch_id: target }
              : {
                  ...(trackBatch ? { batch_no: batchNo.trim() } : {}),
                  ...(expiry ? { expiry_date: expiry } : {}),
                  ...(mfg ? { mfg_date: mfg } : {}),
                },
        }),
      }),
    onSuccess: async () => {
      await refreshBatches(queryClient);
      onClose();
    },
  });
  // Another move needs another key.
  useEffect(() => {
    key.current = crypto.randomUUID();
  }, [target, batchNo, expiry, mfg, quantity, reason]);

  const complete =
    target !== NEW_BATCH || ((!trackBatch || batchNo.trim()) && (!trackExpiry || expiry));
  const amount = Number(quantity);
  return (
    <Dialog open onOpenChange={(o) => !o && !mut.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Move between batches — {batch.item_sku}</DialogTitle>
          <DialogDescription>
            From {batch.batch_no} at {batch.location_code}: {formatNumber(batch.quantity)}{" "}
            {batch.unit_of_measure}. Use this when goods were entered with the wrong batch. The stock
            and its value do not change.
          </DialogDescription>
        </DialogHeader>
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        {knownQuery.isError && <Alert variant="destructive">{knownQuery.error.message}</Alert>}
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="move_target">To batch *</Label>
            <Select id="move_target" value={target} onChange={(e) => setTarget(e.target.value)}>
              <option value={NEW_BATCH}>New batch...</option>
              {known.map((b) => (
                <option key={b.batch_id} value={b.batch_id} disabled={isLater(b.expiry_date)}>
                  {b.batch_no}
                  {b.expiry_date ? ` (exp. ${b.expiry_date})` : ""}
                </option>
              ))}
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="move_quantity">Quantity ({batch.unit_of_measure}) *</Label>
            <Input
              id="move_quantity"
              type="number"
              min="0"
              step="any"
              max={batch.quantity}
              value={quantity}
              onChange={(e) => setQuantity(e.target.value)}
            />
          </div>
          {target === NEW_BATCH && (
            <>
              {trackBatch && (
                <div className="space-y-1.5">
                  <Label htmlFor="move_batch_no">Batch number *</Label>
                  <Input
                    id="move_batch_no"
                    maxLength={64}
                    value={batchNo}
                    onChange={(e) => setBatchNo(e.target.value)}
                  />
                </div>
              )}
              <div className="space-y-1.5">
                <Label htmlFor="move_expiry">Expiry date{trackExpiry || latest ? " *" : ""}</Label>
                <DateInput
                  id="move_expiry"
                  max={latest ?? undefined}
                  value={expiry}
                  onChange={setExpiry}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="move_mfg">Made on</Label>
                <DateInput id="move_mfg" value={mfg} onChange={setMfg} />
              </div>
            </>
          )}
        </div>
        {latest && (
          <p className="text-xs text-muted-foreground">
            You can choose a batch that expires on {latest} or earlier. Only the owner can move goods
            to a later expiry date.
          </p>
        )}
        <ReasonInput value={reason} onChange={setReason} />
        <DialogFooter>
          <Button variant="outline" disabled={mut.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={
              !complete ||
              (target === NEW_BATCH && isLater(expiry)) ||
              !(amount > 0 && amount <= Number(batch.quantity)) ||
              reason.trim().length < MIN_REASON ||
              mut.isPending
            }
            onClick={() => mut.mutate()}
          >
            {mut.isPending ? "Moving..." : "Move"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** A number or date that was typed wrong; it changes in all branches. */
export function BatchCorrectDialog({ batch, trackBatch, trackExpiry, onClose }: BatchDialogProps) {
  const queryClient = useQueryClient();
  const [batchNo, setBatchNo] = useState(batch.batch_no);
  const [expiry, setExpiry] = useState(batch.expiry_date ?? "");
  const [mfg, setMfg] = useState(batch.mfg_date ?? "");
  const [reason, setReason] = useState("");
  const changes = {
    ...(trackBatch && batchNo.trim() !== batch.batch_no ? { batch_no: batchNo.trim() } : {}),
    ...(expiry !== (batch.expiry_date ?? "") ? { expiry_date: expiry || null } : {}),
    ...(mfg !== (batch.mfg_date ?? "") ? { mfg_date: mfg || null } : {}),
  };
  const mut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest(`/inventory/batches/${batch.batch_id}`, {
        method: "PATCH",
        body: JSON.stringify({ ...changes, reason: reason.trim() }),
      }),
    onSuccess: async () => {
      await refreshBatches(queryClient);
      onClose();
    },
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !mut.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            Correct batch {batch.batch_no} — {batch.item_sku}
          </DialogTitle>
          <DialogDescription>
            The change applies in every branch. A batch is not sold after its expiry date.
          </DialogDescription>
        </DialogHeader>
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        <div className="grid gap-3 sm:grid-cols-2">
          {trackBatch && (
            <div className="space-y-1.5">
              <Label htmlFor="correct_no">Batch number *</Label>
              <Input
                id="correct_no"
                maxLength={64}
                value={batchNo}
                onChange={(e) => setBatchNo(e.target.value)}
              />
            </div>
          )}
          <div className="space-y-1.5">
            <Label htmlFor="correct_expiry">Expiry date{trackExpiry ? " *" : ""}</Label>
            <DateInput id="correct_expiry" value={expiry} onChange={setExpiry} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="correct_mfg">Made on</Label>
            <DateInput id="correct_mfg" value={mfg} onChange={setMfg} />
          </div>
        </div>
        <ReasonInput value={reason} onChange={setReason} />
        <DialogFooter>
          <Button variant="outline" disabled={mut.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={
              Object.keys(changes).length === 0 ||
              (trackBatch && !batchNo.trim()) ||
              (trackExpiry && !expiry) ||
              reason.trim().length < MIN_REASON ||
              mut.isPending
            }
            onClick={() => mut.mutate()}
          >
            {mut.isPending ? "Saving..." : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TrackingDialog({ item, onClose }: { item: ItemWithStock; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [batch, setBatch] = useState(item.track_batch);
  const [expiry, setExpiry] = useState(item.track_expiry);
  const [reason, setReason] = useState("");
  const tracked = tracksBatches(item);
  const willTrack = batch || expiry;
  const onHand = `${formatNumber(item.total_on_hand)} ${item.unit_of_measure}`;
  const mut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest(`/items/${item.id}/batch-tracking`, {
        method: "PUT",
        body: JSON.stringify({ track_batch: batch, track_expiry: expiry, reason: reason.trim() }),
      }),
    onSuccess: async () => {
      await refreshBatches(queryClient);
      onClose();
    },
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !mut.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Batches and expiry dates — {item.sku}</DialogTitle>
          <DialogDescription>
            This applies to the item in every branch. No stock may be on the way on a transfer when
            tracking starts or stops.
          </DialogDescription>
        </DialogHeader>
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        <label className="flex items-center gap-2 text-sm font-medium">
          <input type="checkbox" checked={batch} onChange={(e) => setBatch(e.target.checked)} />
          Batch number
        </label>
        <label className="flex items-center gap-2 text-sm font-medium">
          <input type="checkbox" checked={expiry} onChange={(e) => setExpiry(e.target.checked)} />
          Expiry date
        </label>
        <Alert>
          {!tracked && willTrack
            ? `Stock of today (${onHand}) goes into one batch "No batch (older stock)", which is sold first. Use "Move between batches" to put it into its real batches. From now on every delivery needs its ${[batch && "batch number", expiry && "expiry date"].filter(Boolean).join(" and ")}, and the item cannot be sold below zero.`
            : tracked && !willTrack
              ? "The quantities per batch are cleared. The stock itself stays. Expired stock must be written off or returned first, in every branch."
              : "Batches that exist already stay as they are. The change applies to new deliveries."}
        </Alert>
        <ReasonInput value={reason} onChange={setReason} />
        <DialogFooter>
          <Button variant="outline" disabled={mut.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={
              (batch === item.track_batch && expiry === item.track_expiry) ||
              reason.trim().length < MIN_REASON ||
              mut.isPending
            }
            onClick={() => mut.mutate()}
          >
            {mut.isPending ? "Saving..." : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** "Batches: number and expiry date  [Change]" in the list of item facts. */
export function ItemTrackingControl({ item }: { item: ItemWithStock }) {
  const { canSwitch } = useBatchRights();
  const [open, setOpen] = useState(false);
  if (item.item_type !== "goods" || item.is_serialized) return null;
  const label = [item.track_batch && "Batch number", item.track_expiry && "Expiry date"]
    .filter(Boolean)
    .join(" and ");
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-muted-foreground">Batch tracking</span>
      <span className="flex items-center gap-2">
        {label || "Off"}
        {canSwitch && (
          <Button size="sm" variant="outline" className="h-7" onClick={() => setOpen(true)}>
            Change
          </Button>
        )}
      </span>
      {open && <TrackingDialog item={item} onClose={() => setOpen(false)} />}
    </div>
  );
}

/** Stock per batch of one item in the active branches. */
export function ItemBatchesCard({ item }: { item: ItemWithStock }) {
  const canRead = useAuth().hasPermission("inventory:read");
  const { canMoveIn, canCorrect } = useBatchRights();
  const [action, setAction] = useState<{ kind: "move" | "correct"; batch: BatchStock } | null>(
    null
  );
  const tracked = tracksBatches(item);
  const query = useQuery({
    queryKey: ["items", "batches", item.id, "all"],
    queryFn: () =>
      apiRequest<PaginatedResponse<BatchStock>>(
        `/inventory/batches?item_id=${item.id}&page_size=200`
      ),
    enabled: tracked && canRead,
  });
  if (!tracked || !canRead) return null;
  const rows = query.data?.items ?? [];
  const Shown = action?.kind === "correct" ? BatchCorrectDialog : BatchMoveDialog;
  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle>Batches</CardTitle>
        <Link
          to={`/expiry-dates?search=${encodeURIComponent(item.sku)}&status=all`}
          className="text-xs font-medium text-primary hover:underline"
        >
          Open in Expiry dates
        </Link>
      </CardHeader>
      <CardContent className="p-0">
        {query.isError && (
          <Alert variant="destructive" className="m-3">
            {query.error.message}
          </Alert>
        )}
        <Table sortable>
          <TableHeader>
            <TableRow>
              <TableHead>Batch</TableHead>
              <TableHead>Location</TableHead>
              <TableHead>Made on</TableHead>
              <TableHead>Expiry date</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Quantity</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={7} className="py-6 text-center text-muted-foreground">
                  {query.isLoading ? "Loading batches..." : "No stock in any batch."}
                </TableCell>
              </TableRow>
            )}
            {rows.map((b) => (
              <TableRow key={`${b.batch_id}-${b.location_id}`}>
                <TableCell className="font-mono text-xs font-medium">{b.batch_no}</TableCell>
                <TableCell className="text-xs">
                  {b.location_code} — {b.location_name}
                </TableCell>
                <TableCell className="text-xs">{b.mfg_date ?? "—"}</TableCell>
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
                <TableCell className="space-x-1 whitespace-nowrap text-right">
                  {canMoveIn(b.branch_id) && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => setAction({ kind: "move", batch: b })}
                    >
                      Move between batches
                    </Button>
                  )}
                  {canCorrect && !b.is_placeholder && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setAction({ kind: "correct", batch: b })}
                    >
                      Correct
                    </Button>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
      {action && (
        <Shown
          batch={action.batch}
          trackBatch={item.track_batch}
          trackExpiry={item.track_expiry}
          onClose={() => setAction(null)}
        />
      )}
    </Card>
  );
}
