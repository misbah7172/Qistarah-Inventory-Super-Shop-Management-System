import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Minus, Plus, Printer, ScanLine, ShoppingBag, Trash2 } from "lucide-react";
import { useMemo, useRef, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import {
  AccountQuickAddSelect,
  LocationQuickAddSelect,
  PartyQuickAddSelect,
} from "@/components/common/QuickAddEntity";
import { QUICK_ADD_SUBTYPES } from "@/lib/accounts";
import { UnitPicker } from "@/components/common/UnitPicker";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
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
import { SaleError } from "@/features/sales/SaleError";
import { ListPriceHint } from "@/features/sales/SalesLineEditor";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { minPriceOverride, trimDecimal, useListPrices } from "@/lib/prices";
import {
  baseQuantity,
  defaultUnit,
  formatQuantity,
  lineFields,
  priceInUnit,
  typedPrice,
  type LineUnit,
} from "@/lib/units";
import { printElementInIframe } from "@/lib/printHtml";
import type {
  Account,
  CustomerSummary,
  ItemWithStock,
  Location,
  PaginatedResponse,
  QuickSaleOut,
} from "@/types/api";

interface CartLine {
  item: ItemWithStock;
  /** Quantity and price in `unit`. */
  quantity: number;
  /** Null: the price list decides. */
  unit_price: string | null;
  unit: LineUnit;
  serials: string;
}

type PayMethod = "cash" | "card" | "bank_transfer" | "cheque" | "other";

function newKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random()}`;
}

const round2 = (n: number) => Math.round(n * 100) / 100;

export function QuickSalePage() {
  const { hasPermission } = useAuth();
  const { symbol, companyName } = useCurrency();
  const queryClient = useQueryClient();
  const money = (v: string | number) => formatCurrency(String(v), symbol);
  const canSell = hasPermission("sales:post");

  const [search, setSearch] = useState("");
  const [draftCart, setCart] = useState<CartLine[]>([]);
  const [customerId, setCustomerId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [method, setMethod] = useState<PayMethod>("cash");
  const [depositId, setDepositId] = useState("");
  const [tendered, setTendered] = useState("");
  const [reference, setReference] = useState("");
  const [saleKey, setSaleKey] = useState(newKey);
  const [receipt, setReceipt] = useState<QuickSaleOut | null>(null);
  const [scanError, setScanError] = useState("");
  const receiptRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const term = search.trim();
  const itemsQuery = useQuery({
    queryKey: ["items", "quick-sale", term],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>(
        `/items?page=1&page_size=48${term ? `&search=${encodeURIComponent(term)}` : ""}`
      ),
    placeholderData: (prev) => prev,
  });
  const customersQuery = useQuery({
    queryKey: ["sales", "customers"],
    queryFn: () => apiRequest<CustomerSummary[]>("/sales/customers"),
  });
  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });
  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
  });

  const sellable = useMemo(
    () =>
      (itemsQuery.data?.items ?? []).filter(
        (i) => !i.is_archived && i.stock_status !== "archived"
      ),
    [itemsQuery.data]
  );
  const matches = sellable.slice(0, 24);
  const bankAccounts = (accountsQuery.data ?? []).filter(
    (a) => a.is_active && a.account_subtype === "cash_bank"
  );

  const prices = useListPrices(
    [...matches.map((i) => i.id), ...draftCart.map((l) => l.item.id)],
    { customerId }
  );
  const cart = draftCart.map((l) =>
    l.unit_price === null
      ? { ...l, unit_price: trimDecimal(prices.find(l.item.id, l.unit)?.price) || null }
      : l
  );
  const missingPrices = cart.filter((l) => !l.unit_price?.trim());

  const addItem = (item: ItemWithStock) => {
    setCart((c) => {
      const idx = c.findIndex((l) => l.item.id === item.id);
      if (idx >= 0) {
        return c.map((l, i) => (i === idx ? { ...l, quantity: l.quantity + 1 } : l));
      }
      const unit = defaultUnit(item.units, "sell");
      return [...c, { item, quantity: 1, unit_price: null, unit, serials: "" }];
    });
    setSearch("");
    setScanError("");
    searchRef.current?.focus();
  };

  const onScan = () => {
    const wanted = term.toLowerCase();
    if (!wanted || itemsQuery.isFetching) return;
    const exact = sellable.find((i) => i.sku.toLowerCase() === wanted);
    if (exact) addItem(exact);
    else if (matches.length === 1) addItem(matches[0]);
    else setScanError(`No unique item for "${search.trim()}"`);
  };

  const updateLine = (idx: number, patch: Partial<CartLine>) =>
    setCart((c) => c.map((l, i) => (i === idx ? { ...l, ...patch } : l)));

  const total = round2(
    cart.reduce((s, l) => s + l.quantity * (Number(l.unit_price) || 0), 0)
  );
  const tenderedNum = tendered ? Number(tendered) : null;
  const change = tenderedNum !== null ? round2(tenderedNum - total) : 0;
  const serialProblems = cart.filter(
    (l) =>
      l.item.is_serialized &&
      l.serials.split(/[\s,;]+/).filter(Boolean).length !== baseQuantity(l.quantity, l.unit)
  );

  const saleMut = useMutation<QuickSaleOut, ApiError, string | undefined>({
    mutationFn: (reason) =>
      apiRequest<QuickSaleOut>("/sales/quick-sale", {
        method: "POST",
        headers: { "Idempotency-Key": saleKey },
        body: JSON.stringify({
          customer_id: customerId || null,
          location_id: locationId || null,
          payment_method: method,
          deposit_account_id: depositId || null,
          amount_tendered: tendered || null,
          reference_number: reference.trim() || null,
          ...minPriceOverride(reason),
          lines: cart.map((l) => ({
            item_id: l.item.id,
            ...lineFields(
              { unit: l.unit, quantity: String(l.quantity), price: l.unit_price?.trim() || undefined },
              { quantity: "quantity", price: "unit_price" }
            ),
            serial_numbers: l.item.is_serialized
              ? l.serials.split(/[\s,;]+/).filter(Boolean)
              : [],
          })),
        }),
      }),
    onSuccess: (data) => {
      setReceipt(data);
      setCart([]);
      setTendered("");
      setReference("");
      setSaleKey(newKey());
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["sales"] });
      queryClient.invalidateQueries({ queryKey: ["accounting"] });
      queryClient.invalidateQueries({ queryKey: ["banking"] });
    },
  });

  const canCheckout =
    canSell &&
    cart.length > 0 &&
    total > 0 &&
    missingPrices.length === 0 &&
    !prices.pending &&
    serialProblems.length === 0 &&
    (tenderedNum === null || tenderedNum >= total) &&
    !saleMut.isPending;

  if (!canSell) {
    return (
      <Alert variant="destructive">
        Quick Sale posts invoices and payments and needs the sales:post permission.
      </Alert>
    );
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-semibold">
          <ShoppingBag className="h-6 w-6" /> Quick Sale
        </h1>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_380px]">
        <div className="space-y-4">
          <Card>
            <CardContent className="space-y-3 pt-6">
              <div className="flex gap-2">
                <div className="relative flex-1">
                  <ScanLine className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
                  <Input
                    ref={searchRef}
                    autoFocus
                    className="pl-9"
                    placeholder="Scan barcode / type SKU or name, Enter to add"
                    value={search}
                    onChange={(e) => {
                      setSearch(e.target.value);
                      setScanError("");
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        onScan();
                      }
                    }}
                  />
                </div>
              </div>
              {scanError && <p className="text-sm text-destructive">{scanError}</p>}
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-4">
                {matches.map((i) => (
                  <button
                    key={i.id}
                    type="button"
                    onClick={() => addItem(i)}
                    className="rounded-md border p-2 text-left text-sm transition hover:border-primary hover:bg-accent"
                  >
                    <div className="truncate font-medium">{i.name}</div>
                    <div className="truncate font-mono text-xs text-muted-foreground">{i.sku}</div>
                    <div className="mt-1 flex items-center justify-between">
                      <span>
                        {prices.find(i.id, null)?.price
                          ? money(prices.find(i.id, null)?.price ?? "")
                          : prices.pending
                            ? "..."
                            : "No price"}
                      </span>
                      <span className="text-xs text-muted-foreground">
                        {i.item_type === "service" ? "service" : `${Number(i.total_available)} avail`}
                      </span>
                    </div>
                  </button>
                ))}
                {matches.length === 0 && (
                  <p className="col-span-full text-sm text-muted-foreground">No matching items.</p>
                )}
              </div>
            </CardContent>
          </Card>

          <Card>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Item</TableHead>
                  <TableHead className="w-36 text-center">Qty</TableHead>
                  <TableHead className="w-32">Price (incl. VAT)</TableHead>
                  <TableHead className="text-right">Amount</TableHead>
                  <TableHead className="w-10" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {cart.length === 0 && (
                  <TableRow>
                    <TableCell colSpan={5} className="text-center text-muted-foreground">
                      Cart is empty.
                    </TableCell>
                  </TableRow>
                )}
                {cart.map((l, idx) => (
                  <TableRow key={l.item.id}>
                    <TableCell>
                      <div className="font-medium">{l.item.name}</div>
                      <div className="font-mono text-xs text-muted-foreground">{l.item.sku}</div>
                      {l.item.is_serialized && (
                        <Input
                          className="mt-1 h-8 text-xs"
                          placeholder={`${baseQuantity(l.quantity, l.unit)} serial number(s), comma separated`}
                          value={l.serials}
                          onChange={(e) => updateLine(idx, { serials: e.target.value })}
                        />
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex items-center justify-center gap-1">
                        <Button
                          size="icon"
                          variant="outline"
                          className="h-8 w-8"
                          onClick={() =>
                            l.quantity > 1
                              ? updateLine(idx, { quantity: l.quantity - 1 })
                              : setCart((c) => c.filter((_, i) => i !== idx))
                          }
                        >
                          <Minus className="h-3 w-3" />
                        </Button>
                        <Input
                          className="h-8 w-14 text-center"
                          inputMode="numeric"
                          value={l.quantity}
                          onChange={(e) =>
                            updateLine(idx, { quantity: Math.max(1, Number(e.target.value) || 1) })
                          }
                        />
                        <Button
                          size="icon"
                          variant="outline"
                          className="h-8 w-8"
                          onClick={() => updateLine(idx, { quantity: l.quantity + 1 })}
                        >
                          <Plus className="h-3 w-3" />
                        </Button>
                      </div>
                      <UnitPicker
                        units={l.item.units}
                        baseUnit={l.item.unit_of_measure}
                        value={l.unit}
                        quantity={l.quantity}
                        onChange={(unit) =>
                          updateLine(idx, {
                            unit,
                            unit_price:
                              draftCart[idx].unit_price === null
                                ? null
                                : priceInUnit(l.unit_price, l.unit, unit),
                          })
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <Input
                        className="h-8"
                        inputMode="decimal"
                        value={l.unit_price ?? ""}
                        placeholder={prices.pending ? "..." : "Enter price"}
                        onChange={(e) => updateLine(idx, { unit_price: e.target.value })}
                      />
                      <ListPriceHint
                        listed={prices.find(l.item.id, l.unit)}
                        price={l.unit_price}
                        quantity={String(l.quantity)}
                        typed={draftCart[idx].unit_price !== null}
                        symbol={symbol}
                        onUse={() => updateLine(idx, { unit_price: null })}
                      />
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {money(round2(l.quantity * (Number(l.unit_price) || 0)))}
                    </TableCell>
                    <TableCell>
                      <Button
                        size="icon"
                        variant="ghost"
                        className="h-8 w-8"
                        onClick={() => setCart((c) => c.filter((_, i) => i !== idx))}
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Card>
        </div>

        <Card className="h-fit lg:sticky lg:top-4">
          <CardHeader>
            <CardTitle>Checkout</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="space-y-1">
              <Label>Customer</Label>
              <PartyQuickAddSelect partyType="customer" value={customerId} onChange={(v) => setCustomerId(v)}>
                <option value="">Walk-in Customer</option>
                {(customersQuery.data ?? [])
                  .filter((c) => !c.recipient.is_archived)
                  .map((c) => (
                    <option key={c.recipient.id} value={c.recipient.id}>
                      {c.recipient.name}
                    </option>
                  ))}
              </PartyQuickAddSelect>
            </div>
            <div className="space-y-1">
              <Label>Warehouse</Label>
              <LocationQuickAddSelect value={locationId} onChange={(v) => setLocationId(v)}>
                <option value="">Default warehouse</option>
                {(locationsQuery.data ?? [])
                  .filter((l) => l.is_active)
                  .map((l) => (
                    <option key={l.id} value={l.id}>
                      {l.code} - {l.name}
                    </option>
                  ))}
              </LocationQuickAddSelect>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div className="space-y-1">
                <Label>Payment</Label>
                <Select value={method} onChange={(e) => setMethod(e.target.value as PayMethod)}>
                  <option value="cash">Cash</option>
                  <option value="card">Card</option>
                  <option value="bank_transfer">Bank transfer</option>
                  <option value="cheque">Cheque</option>
                  <option value="other">Other</option>
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Deposit to</Label>
                <AccountQuickAddSelect allowedSubtypes={QUICK_ADD_SUBTYPES.bank} value={depositId} onChange={(v) => setDepositId(v)}>
                  <option value="">{method === "cash" ? "1000 Cash" : "Default bank"}</option>
                  {bankAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.code} - {a.name}
                    </option>
                  ))}
                </AccountQuickAddSelect>
              </div>
            </div>
            {method !== "cash" && (
              <div className="space-y-1">
                <Label>Reference</Label>
                <Input
                  placeholder="Card slip / transfer ref"
                  value={reference}
                  onChange={(e) => setReference(e.target.value)}
                />
              </div>
            )}
            <div className="rounded-md bg-muted p-3">
              <div className="flex justify-between text-lg font-semibold">
                <span>Total</span>
                <span className="tabular-nums">{money(total)}</span>
              </div>
            </div>
            <div className="space-y-1">
              <Label>Amount tendered</Label>
              <Input
                inputMode="decimal"
                placeholder={total ? String(total) : "0"}
                value={tendered}
                onChange={(e) => setTendered(e.target.value)}
              />
              {tenderedNum !== null && (
                <p
                  className={`text-sm ${change < 0 ? "text-destructive" : "text-muted-foreground"}`}
                >
                  {change < 0 ? `Short by ${money(-change)}` : `Change due: ${money(change)}`}
                </p>
              )}
            </div>
            {serialProblems.length > 0 && (
              <Alert variant="destructive">
                Enter exactly one serial number per unit for:{" "}
                {serialProblems.map((l) => l.item.sku).join(", ")}
              </Alert>
            )}
            {missingPrices.length > 0 && !prices.pending && (
              <Alert variant="destructive">
                Enter a price for: {missingPrices.map((l) => l.item.sku).join(", ")}
              </Alert>
            )}
            <SaleError
              error={saleMut.error}
              pending={saleMut.isPending || !canCheckout}
              onApprove={saleMut.mutate}
            />
            <Button
              className="h-12 w-full text-base"
              disabled={!canCheckout}
              onClick={() => saleMut.mutate(undefined)}
            >
              {saleMut.isPending ? "Processing…" : `Complete sale ${total ? money(total) : ""}`}
            </Button>
            {cart.length > 0 && (
              <Button variant="ghost" className="w-full" onClick={() => setCart([])}>
                Clear cart
              </Button>
            )}
          </CardContent>
        </Card>
      </div>

      <Dialog open={!!receipt} onOpenChange={(o) => !o && setReceipt(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Sale complete</DialogTitle>
          </DialogHeader>
          {receipt && (
            <div ref={receiptRef} className="space-y-3 font-mono text-sm">
              <div className="text-center">
                <div className="font-bold">{companyName}</div>
                <div>Sales Receipt</div>
                <div className="text-xs">
                  {receipt.invoice.invoice_number} · {receipt.payment.payment_number}
                </div>
                <div className="text-xs">
                  {receipt.invoice.invoice_date} · {receipt.invoice.customer_name}
                </div>
              </div>
              <table className="w-full text-xs">
                <tbody>
                  {receipt.invoice.lines.map((l) => (
                    <tr key={l.id}>
                      <td className="py-0.5">
                        {l.item_name}
                        <div className="text-[10px] opacity-70">
                          {formatQuantity(l.quantity, l.unit_of_measure, l.entry)} x{" "}
                          {money(typedPrice(l.unit_price, l.entry) ?? "0")}
                        </div>
                      </td>
                      <td className="text-right align-top">{money(l.line_total)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="border-t pt-2">
                <div className="flex justify-between font-bold">
                  <span>Total</span>
                  <span>{money(receipt.invoice.total)}</span>
                </div>
                <div className="flex justify-between">
                  <span>Paid ({receipt.payment.payment_method.replace("_", " ")})</span>
                  <span>{money(receipt.amount_tendered ?? receipt.invoice.total)}</span>
                </div>
                <div className="flex justify-between">
                  <span>Change</span>
                  <span>{money(receipt.change_due)}</span>
                </div>
              </div>
              <div className="text-center text-xs">
                <Badge variant="success">PAID</Badge>
                <div className="mt-1">Thank you!</div>
              </div>
            </div>
          )}
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() =>
                printElementInIframe(receiptRef.current, {
                  title: "Receipt",
                  pageSizeCss: "80mm auto",
                  pageMarginMm: 3,
                })
              }
            >
              <Printer className="mr-2 h-4 w-4" /> Print receipt
            </Button>
            <Button onClick={() => setReceipt(null)}>New sale</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
