/** Makes many items from one product: choose sizes / colours / materials, check, create. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { VARIANT_AXES, VARIANT_AXIS_LABEL } from "@/components/common/CatalogueBits";
import { refreshEntityLists } from "@/components/common/QuickAddEntity";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { trimDecimal } from "@/lib/prices";
import type {
  InventoryItem,
  VariantAxis,
  VariantGenerateResult,
  VariantGroup,
  VariantPreview,
  VariantPreviewRow,
} from "@/types/api";

type AxisText = Record<VariantAxis, string>;
type Attributes = Partial<Record<VariantAxis, string>>;

interface EditableRow extends VariantPreviewRow {
  include: boolean;
  price: string;
}

const EMPTY: AxisText = { size: "", colour: "", material: "" };
const PLACEHOLDER: AxisText = {
  size: "e.g. 20 cm, 24 cm, 28 cm",
  colour: "e.g. Red, Black",
  material: "e.g. Steel, Aluminium",
};

function splitValues(text: string): string[] {
  const seen = new Set<string>();
  return text
    .split(",")
    .map((v) => v.trim().replace(/\s+/g, " "))
    .filter((v) => {
      const key = v.normalize("NFKC").toLowerCase();
      if (!v || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

export function canHaveVariants(item: InventoryItem): boolean {
  return (item.item_type === "goods" || item.item_type === "component") && !item.is_archived;
}

interface VariantGeneratorDialogProps {
  item: InventoryItem | null;
  onOpenChange: (open: boolean) => void;
  onCreated?: (result: VariantGenerateResult) => void;
}

export function VariantGeneratorDialog({
  item,
  onOpenChange,
  onCreated,
}: VariantGeneratorDialogProps) {
  const queryClient = useQueryClient();
  const { symbol } = useCurrency();
  const [texts, setTexts] = useState<AxisText>(EMPTY);
  const [groupName, setGroupName] = useState("");
  const [skuPrefix, setSkuPrefix] = useState("");
  const [isVariant, setIsVariant] = useState(false);
  const [own, setOwn] = useState<Attributes>({});
  const [rows, setRows] = useState<EditableRow[] | null>(null);
  // One key per version of the list: a double click or retry cannot create the items twice.
  const idempotencyKey = useRef("");

  const groupId = item?.variant_group_id ?? null;
  const groupQuery = useQuery({
    queryKey: ["variant-groups", groupId],
    queryFn: () => apiRequest<VariantGroup>(`/variant-groups/${groupId}`),
    enabled: Boolean(groupId),
  });
  const group = groupId ? groupQuery.data : undefined;

  const updateRows = (next: EditableRow[] | null) => {
    idempotencyKey.current = crypto.randomUUID();
    setRows(next);
  };

  const usedAxes = groupId ? (group?.attributes.map((a) => a.key) ?? []) : VARIANT_AXES;
  const axes = usedAxes
    .map((key) => ({ key, values: splitValues(texts[key]) }))
    .filter((axis) => axis.values.length > 0);
  const sourceAttributes: Attributes | null =
    !groupId && isVariant
      ? Object.fromEntries(
          axes.map((a) => {
            const chosen = own[a.key];
            return [a.key, chosen && a.values.includes(chosen) ? chosen : a.values[0]];
          })
        )
      : null;

  const preview = useMutation<VariantPreview, ApiError>({
    mutationFn: () =>
      apiRequest<VariantPreview>(`/items/${item?.id}/variants/preview`, {
        method: "POST",
        body: JSON.stringify({
          sku_prefix: skuPrefix.trim() || null,
          axes,
          source_attributes: sourceAttributes,
        }),
      }),
    onSuccess: (result) => {
      generate.reset();
      updateRows(
        result.rows.map((r) => ({
          ...r,
          include: !r.exists,
          price: trimDecimal(item?.selling_price),
        }))
      );
    },
  });

  const chosen = (rows ?? []).filter((r) => r.include && !r.exists);

  const generate = useMutation<VariantGenerateResult, ApiError>({
    mutationFn: () =>
      apiRequest<VariantGenerateResult>(`/items/${item?.id}/variants/generate`, {
        method: "POST",
        headers: { "Idempotency-Key": idempotencyKey.current },
        body: JSON.stringify({
          group_name: groupId ? null : groupName.trim() || null,
          axes,
          source_attributes: sourceAttributes,
          variants: chosen.map((r) => ({
            attributes: r.attributes,
            sku: r.sku.trim(),
            name: r.name.trim(),
            selling_price: r.price.trim() || null,
          })),
        }),
      }),
    onSuccess: async (result) => {
      await Promise.all([
        refreshEntityLists(queryClient, "item"),
        queryClient.invalidateQueries({ queryKey: ["variant-groups"] }),
      ]);
      onOpenChange(false);
      onCreated?.(result);
    },
  });

  const itemId = item?.id;
  const itemName = item?.name ?? "";
  const resetPreview = preview.reset;
  const resetGenerate = generate.reset;
  useEffect(() => {
    if (!itemId) return;
    setTexts(EMPTY);
    setGroupName(itemName);
    setSkuPrefix("");
    setIsVariant(false);
    setOwn({});
    setRows(null);
    resetPreview();
    resetGenerate();
  }, [itemId, itemName, resetPreview, resetGenerate]);

  // An existing group keeps its options: start from the values it already has.
  useEffect(() => {
    if (!itemId || !group) return;
    const next = { ...EMPTY };
    for (const axis of group.attributes) next[axis.key] = axis.values.slice(0, 20).join(", ");
    setTexts(next);
  }, [itemId, group]);

  const patchRow = (index: number, patch: Partial<EditableRow>) =>
    updateRows((rows ?? []).map((r, i) => (i === index ? { ...r, ...patch } : r)));

  const badRow = chosen.some(
    (r) => !r.sku.trim() || !r.name.trim() || !(Number(r.price || "0") >= 0)
  );
  const missingAxis = Boolean(groupId) && axes.length !== usedAxes.length;

  return (
    <Dialog open={Boolean(item)} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[88vh] max-w-4xl overflow-y-auto p-5">
        <DialogHeader>
          <DialogTitle>Make variants — {item?.name}</DialogTitle>
          <DialogDescription>
            {rows
              ? "2. Check the list. You can change the SKU, name and price."
              : "1. Choose options. Each combination becomes its own item with its own stock."}
          </DialogDescription>
        </DialogHeader>

        {groupQuery.isError && <Alert variant="destructive">{groupQuery.error.message}</Alert>}

        {!rows ? (
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              preview.mutate();
            }}
          >
            {preview.isError && <Alert variant="destructive">{preview.error.message}</Alert>}
            <div className="space-y-3">
              {usedAxes.map((axis) => (
                <div key={axis} className="space-y-1.5">
                  <Label htmlFor={`axis_${axis}`}>{VARIANT_AXIS_LABEL[axis]}</Label>
                  <Input
                    id={`axis_${axis}`}
                    placeholder={PLACEHOLDER[axis]}
                    value={texts[axis]}
                    onChange={(e) => setTexts((prev) => ({ ...prev, [axis]: e.target.value }))}
                  />
                </div>
              ))}
              <p className="text-xs text-muted-foreground">
                {groupId
                  ? "This item already has variants. Add new values to the lists; the ones you have are kept."
                  : "Put a comma between values. Leave an option empty if you do not need it."}
              </p>
            </div>

            {!groupId && axes.length > 0 && (
              <div className="space-y-2 rounded-md border p-3">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <input
                    type="checkbox"
                    className="h-4 w-4 rounded border-input"
                    checked={isVariant}
                    onChange={(e) => setIsVariant(e.target.checked)}
                  />
                  {item?.sku} is itself one of these variants
                </label>
                {isVariant && (
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    {axes.map((axis) => (
                      <div key={axis.key} className="space-y-1.5">
                        <Label htmlFor={`own_${axis.key}`}>
                          Its {VARIANT_AXIS_LABEL[axis.key].toLowerCase()}
                        </Label>
                        <Select
                          id={`own_${axis.key}`}
                          value={sourceAttributes?.[axis.key] ?? ""}
                          onChange={(e) =>
                            setOwn((prev) => ({ ...prev, [axis.key]: e.target.value }))
                          }
                        >
                          {axis.values.map((v) => (
                            <option key={v} value={v}>
                              {v}
                            </option>
                          ))}
                        </Select>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {!groupId && (
                <div className="space-y-1.5">
                  <Label htmlFor="group_name">Group name</Label>
                  <Input
                    id="group_name"
                    maxLength={160}
                    value={groupName}
                    onChange={(e) => setGroupName(e.target.value)}
                  />
                </div>
              )}
              <div className="space-y-1.5">
                <Label htmlFor="sku_prefix">Start each SKU with (optional)</Label>
                <Input
                  id="sku_prefix"
                  className="font-mono"
                  maxLength={64}
                  placeholder={groupId ? "" : item?.sku}
                  value={skuPrefix}
                  onChange={(e) => setSkuPrefix(e.target.value)}
                />
              </div>
            </div>

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button
                type="submit"
                disabled={axes.length === 0 || missingAxis || preview.isPending}
              >
                {preview.isPending ? "Checking..." : "Next"}
              </Button>
            </DialogFooter>
          </form>
        ) : (
          <div className="space-y-4">
            {generate.isError && <Alert variant="destructive">{generate.error.message}</Alert>}
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-10" />
                  <TableHead>Options</TableHead>
                  <TableHead>SKU</TableHead>
                  <TableHead>Name</TableHead>
                  <TableHead>Price ({symbol})</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((row, index) => {
                  const options = Object.values(row.attributes).join(" / ");
                  if (row.exists) {
                    return (
                      <TableRow key={options} className="bg-muted/40 text-muted-foreground">
                        <TableCell />
                        <TableCell>{options}</TableCell>
                        <TableCell className="font-mono text-xs">{row.sku}</TableCell>
                        <TableCell>{row.name}</TableCell>
                        <TableCell className="text-xs">Already exists</TableCell>
                      </TableRow>
                    );
                  }
                  return (
                    <TableRow key={options} className={row.include ? undefined : "opacity-50"}>
                      <TableCell>
                        <input
                          type="checkbox"
                          className="h-4 w-4 rounded border-input"
                          aria-label={`Create ${options}`}
                          checked={row.include}
                          onChange={(e) => patchRow(index, { include: e.target.checked })}
                        />
                      </TableCell>
                      <TableCell className="whitespace-nowrap text-sm">{options}</TableCell>
                      <TableCell>
                        <Input
                          aria-label={`SKU for ${options}`}
                          className="h-8 min-w-40 font-mono text-xs"
                          maxLength={64}
                          disabled={!row.include}
                          value={row.sku}
                          onChange={(e) => patchRow(index, { sku: e.target.value })}
                        />
                      </TableCell>
                      <TableCell>
                        <Input
                          aria-label={`Name for ${options}`}
                          className="h-8 min-w-56 text-sm"
                          maxLength={160}
                          disabled={!row.include}
                          value={row.name}
                          onChange={(e) => patchRow(index, { name: e.target.value })}
                        />
                      </TableCell>
                      <TableCell>
                        <Input
                          aria-label={`Price for ${options}`}
                          className="h-8 w-28 text-right font-mono text-xs"
                          type="number"
                          min="0"
                          step="any"
                          disabled={!row.include}
                          value={row.price}
                          onChange={(e) => patchRow(index, { price: e.target.value })}
                        />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
            <p className="text-xs text-muted-foreground">
              New items start with no stock and no cost. Enter the cost when you first receive
              each item.
            </p>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={generate.isPending}
                onClick={() => updateRows(null)}
              >
                Back
              </Button>
              <Button
                type="button"
                disabled={chosen.length === 0 || badRow || generate.isPending}
                onClick={() => generate.mutate()}
              >
                {generate.isPending
                  ? "Creating..."
                  : `Create ${chosen.length} ${chosen.length === 1 ? "item" : "items"}`}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
