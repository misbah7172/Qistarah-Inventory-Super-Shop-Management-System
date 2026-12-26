import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import {
  LocationSelectField,
  RecipientSelectField,
} from "@/components/common/QuickAddSelects";
import { formatCurrency, formatItemType } from "@/components/common/StockStatusBadge";
import { ItemQuickAddSelect } from "@/components/common/QuickAddEntity";
import { UnitPicker } from "@/components/common/UnitPicker";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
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
import { COSTS_PERMISSION } from "@/lib/costs";
import {
  AdvancePaymentFields,
  advanceAmountError,
  advancePayload,
  emptyAdvanceDraft,
} from "@/features/purchasing/AdvancePaymentFields";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { defaultUnit, lineFields, priceInUnit, type LineUnit } from "@/lib/units";
import type {
  InventoryItem,
  ItemWithStock,
  Location,
  PaginatedResponse,
  PurchaseOrderDetail,
  Recipient,
} from "@/types/api";

interface PoDraftLine {
  item_id: string;
  item_sku: string;
  item_name: string;
  unit_of_measure: string;
  quantity_ordered: string;
  unit_cost: string;
  /** Pack unit of the quantity and cost; none for the base unit. */
  unit?: LineUnit;
}

interface PrefillLocationState {
  prefillLines?: PoDraftLine[];
  supplierName?: string;
}

export function CreatePurchaseOrderPage() {
  const navigate = useNavigate();
  const routeLocation = useLocation();
  const state = (routeLocation.state as PrefillLocationState | null) ?? null;
  const queryClient = useQueryClient();
  const { symbol } = useCurrency();

  const [vendorId, setVendorId] = useState("");
  const [supplierName, setSupplierName] = useState(state?.supplierName ?? "");
  const [destLocationId, setDestLocationId] = useState("");
  const [expectedDate, setExpectedDate] = useState("");
  const [supplierRef, setSupplierRef] = useState("");
  const [notes, setNotes] = useState("");
  const [selectedItemId, setSelectedItemId] = useState("");
  // Item created from the picker's "+ Add new item" (may be beyond the first page of items).
  const [createdItem, setCreatedItem] = useState<InventoryItem | null>(null);
  const [lines, setLines] = useState<PoDraftLine[]>(state?.prefillLines ?? []);
  const { hasPermission } = useAuth();
  // Without costs:read the PO is ordered at quantity only: no cost inputs or totals, and
  // unit_cost is left out of the request (the API rejects it with 403).
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const canAdvance = hasPermission("purchase_orders:advance") && canSeeCosts;
  const [payAdvance, setPayAdvance] = useState(false);
  const [advance, setAdvance] = useState(emptyAdvanceDraft);
  // One key per form: a double-click cannot create two orders (and two advances).
  const [idempotencyKey] = useState(() => crypto.randomUUID());

  const vendorsQuery = useQuery({
    queryKey: ["recipients", "vendors"],
    queryFn: () => apiRequest<Recipient[]>("/recipients"),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });

  const itemsQuery = useQuery({
    queryKey: ["items", "for-po"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
  });

  const vendors = (vendorsQuery.data ?? []).filter((r) => !r.is_archived);
  // Discontinued items are sold out, not ordered again (the API refuses them).
  const items = (itemsQuery.data?.items ?? []).filter((i) => i.status !== "discontinued");

  const handleVendorChange = (nextId: string) => {
    setVendorId(nextId);
    const v = vendors.find((x) => x.id === nextId);
    if (v) {
      setSupplierName(v.company_name || v.name);
    }
  };

  const addItemLine = () => {
    const item: InventoryItem | undefined =
      items.find((i) => i.id === selectedItemId) ??
      (createdItem?.id === selectedItemId ? createdItem : undefined);
    if (!item || lines.some((l) => l.item_id === item.id)) return;
    const unit = defaultUnit(item.units, "buy");
    setLines((prev) => [
      ...prev,
      {
        item_id: item.id,
        item_sku: item.sku,
        item_name: item.name,
        unit_of_measure: item.unit_of_measure,
        quantity_ordered: "1",
        unit_cost: priceInUnit(item.unit_cost ?? "0", null, unit),
        unit,
      },
    ]);
    if (!supplierName.trim() && item.supplier) {
      setSupplierName(item.supplier);
    }
    setSelectedItemId("");
  };

  const totalCost = lines.reduce(
    (sum, l) => sum + Number(l.quantity_ordered || 0) * Number(l.unit_cost || 0),
    0
  );

  const advanceOn = canAdvance && payAdvance;
  const advanceAmount = advanceOn ? Number(advance.amount || 0) : 0;
  const advanceError = advanceOn
    ? !vendorId
      ? "Select a saved vendor to pay an advance"
      : advanceAmountError(advance.amount, totalCost)
    : null;

  const createMut = useMutation<PurchaseOrderDetail, ApiError, boolean>({
    mutationFn: (submitImmediately) =>
      apiRequest<PurchaseOrderDetail>("/purchase-orders", {
        method: "POST",
        headers: { "Idempotency-Key": `${idempotencyKey}-${submitImmediately ? "order" : "draft"}` },
        body: JSON.stringify({
          vendor_id: vendorId || null,
          supplier_name: supplierName.trim() || null,
          destination_location_id: destLocationId || null,
          expected_date: expectedDate || null,
          supplier_ref: supplierRef.trim() || null,
          notes: notes.trim() || null,
          submit_immediately: submitImmediately,
          items: lines.map((l) => ({
            item_id: l.item_id,
            ...lineFields(
              {
                unit: l.unit ?? null,
                quantity: l.quantity_ordered,
                price: canSeeCosts ? l.unit_cost || "0" : undefined,
              },
              { quantity: "quantity_ordered", price: "unit_cost" }
            ),
          })),
          advance: submitImmediately && advanceOn ? advancePayload(advance) : null,
        }),
      }),
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
      queryClient.invalidateQueries({ queryKey: ["accounting"] });
      queryClient.invalidateQueries({ queryKey: ["banking"] });
      queryClient.invalidateQueries({ queryKey: ["payables"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["reorder-suggestions"] });
      navigate(`/purchase-orders/${created.id}`);
    },
  });

  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/purchase-orders"
          className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Purchase Orders
        </Link>
        <h1 className="mt-1 text-xl font-semibold tracking-tight">New Purchase Order</h1>
      </div>

      {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Supplier &amp; Receiving Location</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="space-y-1">
              <Label>Saved Vendor (optional)</Label>
              <RecipientSelectField
                value={vendorId}
                onChange={handleVendorChange}
                recipients={vendors}
                defaultType="vendor"
                emptyLabel="Manual supplier entry..."
                addLabel="+ Add new vendor..."
                onCreated={(v) => setSupplierName(v.company_name || v.name)}
              />
            </div>
            <div className="space-y-1">
              <Label>Supplier Name *</Label>
              <Input
                placeholder="Enter supplier or vendor name"
                value={supplierName}
                onChange={(e) => setSupplierName(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Receiving Location</Label>
              <LocationSelectField
                value={destLocationId}
                onChange={setDestLocationId}
                locations={locationsQuery.data ?? []}
                emptyLabel="Default (MAIN)"
              />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Order Schedule &amp; Reference</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Expected Delivery Date</Label>
                <Input
                  type="date"
                  value={expectedDate}
                  onChange={(e) => setExpectedDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Vendor Quote / Proforma Ref</Label>
                <Input
                  placeholder="Optional quote or invoice reference"
                  value={supplierRef}
                  onChange={(e) => setSupplierRef(e.target.value)}
                />
              </div>
            </div>
            <div className="space-y-1">
              <Label>Notes (optional)</Label>
              <Textarea
                placeholder="Shipping terms, lead-time notes..."
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Order Line Items</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <ItemQuickAddSelect
              className="max-w-lg flex-1"
              value={selectedItemId}
              onChange={(v, created) => {
                setSelectedItemId(v);
                if (created) setCreatedItem(created);
              }}
            >
              <option value="">Select inventory item to order...</option>
              {items.map((it) => (
                <option key={it.id} value={it.id}>
                  [{formatItemType(it.item_type)}] {it.sku} — {it.name}
                  {canSeeCosts && ` (Avg: ${formatCurrency(it.unit_cost, symbol)})`}
                </option>
              ))}
            </ItemQuickAddSelect>
            <Button type="button" variant="outline" disabled={!selectedItemId} onClick={addItemLine}>
              <Plus className="h-4 w-4" />
              Add Item
            </Button>
          </div>

          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Item</TableHead>
                <TableHead className="w-36 text-right">Order Qty</TableHead>
                {canSeeCosts && (
                  <TableHead className="w-36 text-right">Unit Cost ({symbol})</TableHead>
                )}
                {canSeeCosts && (
                  <TableHead className="text-right">Line Total</TableHead>
                )}
                <TableHead className="w-12" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {lines.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={canSeeCosts ? 5 : 3} className="py-8 text-center text-muted-foreground">
                    Add at least one item to this purchase order.
                  </TableCell>
                </TableRow>
              ) : (
                lines.map((l) => {
                  const lineTotal = Number(l.quantity_ordered || 0) * Number(l.unit_cost || 0);
                  const item =
                    items.find((i) => i.id === l.item_id) ??
                    (createdItem?.id === l.item_id ? createdItem : undefined);
                  return (
                    <TableRow key={l.item_id}>
                      <TableCell>
                        <div className="font-medium">{l.item_name}</div>
                        <div className="font-mono text-xs text-muted-foreground">
                          {l.item_sku} ({l.unit_of_measure})
                        </div>
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0"
                          step={item?.whole_units_only && !l.unit ? "1" : "any"}
                          className="text-right font-mono"
                          value={l.quantity_ordered}
                          onChange={(e) =>
                            setLines((prev) =>
                              prev.map((x) =>
                                x.item_id === l.item_id
                                  ? { ...x, quantity_ordered: e.target.value }
                                  : x
                              )
                            )
                          }
                        />
                        <UnitPicker
                          units={item?.units}
                          baseUnit={l.unit_of_measure}
                          value={l.unit ?? null}
                          quantity={l.quantity_ordered}
                          onChange={(unit) =>
                            setLines((prev) =>
                              prev.map((x) =>
                                x.item_id === l.item_id
                                  ? {
                                      ...x,
                                      unit,
                                      unit_cost: priceInUnit(x.unit_cost, x.unit ?? null, unit),
                                    }
                                  : x
                              )
                            )
                          }
                        />
                      </TableCell>
                      {canSeeCosts && (
                        <TableCell>
                          <Input
                            type="number"
                            min="0"
                            step="any"
                            className="text-right font-mono"
                            value={l.unit_cost}
                            onChange={(e) =>
                              setLines((prev) =>
                                prev.map((x) =>
                                  x.item_id === l.item_id
                                    ? { ...x, unit_cost: e.target.value }
                                    : x
                                )
                              )
                            }
                          />
                        </TableCell>
                      )}
                      {canSeeCosts && (
                        <TableCell className="text-right font-mono text-sm font-medium">
                          {formatCurrency(lineTotal, symbol)}
                        </TableCell>
                      )}
                      <TableCell>
                        <Button
                          variant="ghost"
                          size="icon"
                          onClick={() =>
                            setLines((prev) => prev.filter((x) => x.item_id !== l.item_id))
                          }
                        >
                          <Trash2 className="h-4 w-4 text-destructive" />
                        </Button>
                      </TableCell>
                    </TableRow>
                  );
                })
              )}
            </TableBody>
          </Table>

          {canSeeCosts && (
            <div className="flex justify-end border-t pt-4 text-sm font-semibold">
              Order Total: <span className="ml-2 font-mono">{formatCurrency(totalCost, symbol)}</span>
            </div>
          )}
        </CardContent>
      </Card>

      {canAdvance && (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0">
            <CardTitle>Advance Payment</CardTitle>
            <label className="flex cursor-pointer items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="h-4 w-4 rounded border-input"
                checked={payAdvance}
                onChange={(e) => setPayAdvance(e.target.checked)}
              />
              Pay an advance with this order
            </label>
          </CardHeader>
          {payAdvance && (
            <CardContent className="space-y-3">
              <AdvancePaymentFields value={advance} onChange={setAdvance} max={totalCost} />
              {advanceError && <p className="text-sm text-destructive">{advanceError}</p>}
            </CardContent>
          )}
        </Card>
      )}

      <div className="flex flex-wrap items-center justify-between gap-4 rounded-md border bg-card px-5 py-4">
        <dl className="flex flex-wrap gap-x-8 gap-y-1 text-sm">
          {canSeeCosts && (
            <div>
              <dt className="text-muted-foreground">Order total</dt>
              <dd className="font-mono font-semibold">{formatCurrency(totalCost, symbol)}</dd>
            </div>
          )}
          {advanceOn && (
            <>
              <div>
                <dt className="text-muted-foreground">Advance</dt>
                <dd className="font-mono font-semibold">
                  {formatCurrency(advanceAmount, symbol)}
                </dd>
              </div>
              <div>
                <dt className="text-muted-foreground">Due after advance</dt>
                <dd className="font-mono font-semibold">
                  {formatCurrency(Math.max(0, totalCost - advanceAmount), symbol)}
                </dd>
              </div>
            </>
          )}
        </dl>
        <div className="flex gap-2">
          <Button
            variant="outline"
            disabled={
              !supplierName.trim() || lines.length === 0 || createMut.isPending || advanceOn
            }
            title={advanceOn ? "An advance needs a placed order" : undefined}
            onClick={() => createMut.mutate(false)}
          >
            Save as Draft
          </Button>
          <Button
            disabled={
              !supplierName.trim() ||
              lines.length === 0 ||
              createMut.isPending ||
              advanceError !== null
            }
            onClick={() => createMut.mutate(true)}
          >
            {createMut.isPending
              ? "Saving..."
              : advanceOn
                ? "Place Order & Pay Advance"
                : "Create & Place Order"}
          </Button>
        </div>
      </div>
    </div>
  );
}
