import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { tracksBatches } from "@/lib/batches";
import type { ItemWithStock } from "@/types/api";

/** Same permission as the server: only the super admin holds it. */
const NEGATIVE_STOCK_PERMISSION = "stock:negative_allow";
const MIN_REASON = 3;

type Policy = ItemWithStock["negative_stock_policy"];

const POLICY_LABELS: Record<Policy, string> = {
  inherit: "Follow the company setting",
  allow: "Allow",
  block: "Never allow",
};

interface ChangeDialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  description: string;
  path: string;
  change: Record<string, unknown>;
}

function ChangeDialog({ open, onClose, title, description, path, change }: ChangeDialogProps) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  const saveMut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest(path, {
        method: "PUT",
        body: JSON.stringify({ ...change, reason: reason.trim() }),
      }),
    onSuccess: async () => {
      await Promise.all(
        [["settings"], ["items"], ["item"], ["audit-logs"]].map((queryKey) =>
          queryClient.invalidateQueries({ queryKey })
        )
      );
      setReason("");
      onClose();
    },
  });
  const close = () => {
    if (saveMut.isPending) return;
    saveMut.reset();
    onClose();
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && close()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
        <div className="space-y-1.5">
          <Label htmlFor="negative_stock_reason">Reason *</Label>
          <Input
            id="negative_stock_reason"
            maxLength={500}
            placeholder="Why is this changed?"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <DialogFooter>
          <Button variant="outline" disabled={saveMut.isPending} onClick={close}>
            Cancel
          </Button>
          <Button
            disabled={reason.trim().length < MIN_REASON || saveMut.isPending}
            onClick={() => saveMut.mutate()}
          >
            {saveMut.isPending ? "Saving..." : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function NegativeStockCard({ allowed }: { allowed: boolean }) {
  const canChange = useAuth().hasPermission(NEGATIVE_STOCK_PERMISSION);
  const [open, setOpen] = useState(false);
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          Selling Below Zero Stock
          <Badge variant={allowed ? "warning" : "secondary"}>{allowed ? "On" : "Off"}</Badge>
        </CardTitle>
        <CardDescription>
          When this is on, a sale can be completed before the goods are entered as received. Any
          cost difference is posted when the goods arrive. Items with serial numbers never go
          below zero.
          {!canChange && " Only the super admin can change this."}
        </CardDescription>
      </CardHeader>
      {canChange && (
        <CardContent>
          <Button variant="outline" onClick={() => setOpen(true)}>
            {allowed ? "Switch off" : "Switch on"}
          </Button>
          <ChangeDialog
            open={open}
            onClose={() => setOpen(false)}
            title={allowed ? "Stop selling below zero stock" : "Allow selling below zero stock"}
            description={
              allowed
                ? "New sales need enough stock. Stock that is already below zero stays so until goods arrive or it is corrected. Items set to 'Allow' can still go below zero."
                : "Everyone who can complete a sale can then sell more than is in stock."
            }
            path="/settings/negative-stock"
            change={{ allow: !allowed }}
          />
        </CardContent>
      )}
    </Card>
  );
}

/** Policy of one item; shown to holders of the permission only. */
export function ItemNegativeStockControl({ item }: { item: ItemWithStock }) {
  const canChange = useAuth().hasPermission(NEGATIVE_STOCK_PERMISSION);
  const [next, setNext] = useState<Policy | null>(null);
  if (!canChange) return null;
  const canGoNegative =
    item.item_type === "goods" && !item.is_serialized && !tracksBatches(item);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <Label htmlFor="negative_stock_policy" className="font-normal text-muted-foreground">
        Sell below zero
      </Label>
      <Select
        id="negative_stock_policy"
        className="h-8 w-56 text-xs"
        value={item.negative_stock_policy}
        onChange={(e) => setNext(e.target.value as Policy)}
      >
        {(Object.keys(POLICY_LABELS) as Policy[]).map((p) => (
          <option key={p} value={p} disabled={p === "allow" && !canGoNegative}>
            {POLICY_LABELS[p]}
          </option>
        ))}
      </Select>
      <ChangeDialog
        open={next !== null}
        onClose={() => setNext(null)}
        title={`Sell below zero — ${item.sku}`}
        description={`Change to: ${next ? POLICY_LABELS[next] : ""}`}
        path={`/items/${item.id}/negative-stock`}
        change={{ policy: next }}
      />
    </div>
  );
}
