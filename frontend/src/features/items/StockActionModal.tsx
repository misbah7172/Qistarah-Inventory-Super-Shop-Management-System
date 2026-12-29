import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { BatchEntry, StockBatchChooser } from "@/components/common/BatchPicker";
import { LocationSelectField } from "@/components/common/QuickAddSelects";
import { SerialInputList } from "@/components/common/SerialInputList";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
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
import { Textarea } from "@/components/ui/textarea";
import { ApiError, apiRequest } from "@/lib/api";
import {
  chosenBody,
  chosenProblem,
  newTypedBatch,
  tracksBatches,
  typedBody,
  typedProblem,
  type ChosenBatches,
  type TypedBatch,
} from "@/lib/batches";
import { useCanSeeCosts } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import type { ItemWithStock, Location } from "@/types/api";

export type StockActionMode = "receive" | "transfer";

interface StockActionModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: StockActionMode;
  item: ItemWithStock | null;
}

const formSchema = z.object({
  location_id: z.string().optional(),
  source_location_id: z.string().optional(),
  dest_location_id: z.string().optional(),
  movement_type: z.enum(["purchase_receive", "opening_balance", "return_to_stock"]),
  quantity: z.string().refine((v) => Number(v) > 0, "Quantity must be greater than 0"),
  unit_cost: z
    .string()
    .optional()
    .refine((v) => !v || (!Number.isNaN(Number(v)) && Number(v) >= 0), "Unit cost must be >= 0"),
  reference_id: z.string().optional(),
  reason: z.string().optional(),
});

type FormValues = z.infer<typeof formSchema>;

export function StockActionModal({
  open,
  onOpenChange,
  mode,
  item,
}: StockActionModalProps) {
  const queryClient = useQueryClient();
  const { symbol } = useCurrency();
  // Receipts without costs:read use the current warehouse cost; the cost field is hidden.
  const canSeeCosts = useCanSeeCosts();

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: open,
  });

  const locations = useMemo(() => locationsQuery.data ?? [], [locationsQuery.data]);
  const mainLocation = locations.find((l) => l.code === "MAIN") ?? locations[0];
  const [serialNumbers, setSerialNumbers] = useState<string[]>([]);
  const [typedBatches, setTypedBatches] = useState<TypedBatch[]>([newTypedBatch()]);
  const [chosen, setChosen] = useState<ChosenBatches>(null);

  const {
    register,
    handleSubmit,
    reset,
    setValue,
    watch,
    formState: { errors },
  } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      movement_type: "purchase_receive",
      quantity: "1",
      unit_cost: "",
      reference_id: "",
      reason: "",
    },
  });

  useEffect(() => {
    if (open && mainLocation) {
      setSerialNumbers([]);
      setTypedBatches([newTypedBatch()]);
      setChosen(null);
      reset({
        location_id: mainLocation.id,
        source_location_id: mainLocation.id,
        dest_location_id: locations.find((l) => l.id !== mainLocation.id)?.id ?? mainLocation.id,
        movement_type: "purchase_receive",
        quantity: "1",
        unit_cost: item && Number(item.unit_cost) > 0 ? String(Number(item.unit_cost)) : "",
        reference_id: "",
        reason: "",
      });
    }
  }, [open, mainLocation, locations, item, reset]);

  const currentQty = Number(watch("quantity") || "0");

  const handleSerialsChange = (nextSerials: string[]) => {
    setSerialNumbers(nextSerials);
    if (nextSerials.length > 0) {
      setValue("quantity", String(nextSerials.length), { shouldValidate: true });
    }
  };

  const mutation = useMutation<unknown, ApiError, FormValues>({
    mutationFn: async (values) => {
      if (!item) throw new Error("No item selected");
      if (mode === "receive") {
        return apiRequest("/inventory/receive", {
          method: "POST",
          body: JSON.stringify({
            item_id: item.id,
            location_id: values.location_id || null,
            quantity: values.quantity,
            unit_cost:
              canSeeCosts && values.unit_cost?.trim() ? values.unit_cost.trim() : null,
            movement_type: values.movement_type,
            reference_id: values.reference_id || null,
            serial_numbers: item.is_serialized ? serialNumbers : [],
            batches: typedBody(typedBatches, item, values.quantity),
            reason: values.reason || null,
          }),
        });
      }
      return apiRequest("/inventory/transfer", {
        method: "POST",
        body: JSON.stringify({
          item_id: item.id,
          source_location_id: values.source_location_id,
          dest_location_id: values.dest_location_id,
          quantity: values.quantity,
          serial_numbers: item.is_serialized ? serialNumbers : [],
          batches: chosenBody(chosen),
          reason: values.reason || null,
        }),
      });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["item"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["serials"] });
      onOpenChange(false);
    },
  });

  if (!item) return null;

  const quantity = watch("quantity");
  const batchProblem =
    mode === "receive"
      ? typedProblem(typedBatches, item, quantity)
      : chosenProblem(chosen, quantity);
  const title =
    mode === "receive"
      ? `Receive Stock — ${item.sku}`
      : `Transfer Stock — ${item.sku}`;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {item.name} ({item.unit_of_measure})
          </DialogDescription>
        </DialogHeader>

        <form
          onSubmit={handleSubmit((values) => mutation.mutate(values))}
          className="space-y-4"
        >
          {mutation.isError && (
            <Alert variant="destructive">{mutation.error.message}</Alert>
          )}

          {mode === "receive" && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="movement_type">Receipt Type</Label>
                <Select id="movement_type" {...register("movement_type")}>
                  <option value="purchase_receive">Purchase / Receiving</option>
                  <option value="opening_balance">Opening Balance</option>
                  <option value="return_to_stock">Return to Stock</option>
                </Select>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="location_id">Location</Label>
                <LocationSelectField
                  id="location_id"
                  value={watch("location_id") ?? ""}
                  onChange={(val) => setValue("location_id", val, { shouldDirty: true })}
                  locations={locations}
                />
              </div>
            </div>
          )}

          {mode === "transfer" && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="source_location_id">From Location</Label>
                <LocationSelectField
                  id="source_location_id"
                  value={watch("source_location_id") ?? ""}
                  onChange={(val) => {
                    setValue("source_location_id", val, { shouldDirty: true });
                    setChosen(null);
                  }}
                  locations={locations}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="dest_location_id">To Location</Label>
                <LocationSelectField
                  id="dest_location_id"
                  value={watch("dest_location_id") ?? ""}
                  onChange={(val) => setValue("dest_location_id", val, { shouldDirty: true })}
                  locations={locations}
                />
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="quantity">Quantity ({item.unit_of_measure})</Label>
              <Input
                id="quantity"
                type="number"
                step={item.whole_units_only ? "1" : "any"}
                min="0"
                {...register("quantity")}
              />
              {errors.quantity && (
                <p className="text-xs text-destructive">{errors.quantity.message}</p>
              )}
            </div>
            {mode === "receive" && (
              <>
                {canSeeCosts && (
                  <div className="space-y-1.5">
                    <Label htmlFor="unit_cost">
                      Unit Cost ({symbol})
                    </Label>
                    <Input
                      id="unit_cost"
                      type="number"
                      min="0"
                      step="any"
                      placeholder={formatCurrency(item.unit_cost, symbol)}
                      {...register("unit_cost")}
                    />
                    {errors.unit_cost && (
                      <p className="text-xs text-destructive">{errors.unit_cost.message}</p>
                    )}
                  </div>
                )}
                <div className="space-y-1.5 sm:col-span-2">
                  <Label htmlFor="reference_id">PO / Invoice Ref</Label>
                  <Input
                    id="reference_id"
                    placeholder="Optional PO or invoice reference"
                    {...register("reference_id")}
                  />
                </div>
              </>
            )}
          </div>

          {item.is_serialized && (
            <SerialInputList
              serials={serialNumbers}
              onChange={handleSerialsChange}
              expectedQuantity={Number.isFinite(currentQty) ? currentQty : undefined}
              helperText={
                mode === "receive"
                  ? "Scan supplier S/N stickers (Enter to add) — Quantity updates automatically. Leave blank to auto-generate QST serials."
                  : "Optional: scan specific serial numbers to affect, or leave blank to auto-select from FIFO in-stock units."
              }
            />
          )}

          {tracksBatches(item) &&
            (mode === "receive" ? (
              <BatchEntry
                rows={typedBatches}
                flags={item}
                quantity={quantity}
                unit={item.unit_of_measure}
                onChange={setTypedBatches}
              />
            ) : (
              <StockBatchChooser
                itemId={item.id}
                locationId={watch("source_location_id") ?? ""}
                expired="show"
                chosen={chosen}
                onChange={setChosen}
                quantity={quantity}
                unit={null}
                baseUnit={item.unit_of_measure}
              />
            ))}
          {batchProblem && <p className="text-xs text-destructive">{batchProblem}</p>}

          <div className="space-y-1.5">
            <Label htmlFor="reason">Notes / Reason</Label>
            <Textarea
              id="reason"
              placeholder="Optional reference or delivery note..."
              {...register("reason")}
            />
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={mutation.isPending || batchProblem !== null}>
              {mutation.isPending ? "Recording..." : "Confirm Stock Movement"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
