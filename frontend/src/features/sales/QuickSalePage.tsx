import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CornerDownLeft, Minus, Pause, Plus, Printer, ReceiptText, ShoppingBag, Trash2, Undo2 } from "lucide-react";
import { type KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import {
  AccountQuickAddSelect,
  LocationQuickAddSelect,
  PartyQuickAddSelect,
} from "@/components/common/QuickAddEntity";
import { dayText, useCurrentDrawer, useOwnDrawerAccount } from "@/features/pos/cashApi";
import { CheckoutReceipt, ReturnReceipt } from "@/features/pos/CheckoutReceipt";
import { CounterCheckout } from "@/features/pos/CounterCheckout";
import { CustomerFinder } from "@/features/pos/CustomerFinder";
import { DiscountInput } from "@/features/pos/DiscountInput";
import { badDiscount, discountFields, NO_DISCOUNT, type Discount } from "@/features/pos/discount";
import { HeldBillsDialog, HoldDialog, useHeldBills } from "@/features/pos/HeldBills";
import { CHECKOUT } from "@/features/pos/payments";
import { ReturnCheckout } from "@/features/pos/ReturnCheckout";
import { ReturnGoodsDialog } from "@/features/pos/ReturnGoods";
import type { ReturnPick } from "@/features/pos/returns";
import { useShortcuts } from "@/features/pos/useShortcuts";
import { QUICK_ADD_SUBTYPES, moneyAccounts } from "@/lib/accounts";
import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import { StockBatchChooser } from "@/components/common/BatchPicker";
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
import { StockWarning, useStockProblems } from "@/features/sales/StockWarning";
import { ApiError, apiRequest } from "@/lib/api";
import { chosenBody, chosenProblem, tracksBatches, type ChosenBatches } from "@/lib/batches";
import { resolveWriteBranch, useOnBranchSwitch } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import { minPriceOverride, trimDecimal, useListPrices } from "@/lib/prices";
import {
  addScan,
  detectSymbology,
  exactBase,
  lineAmount,
  lineScanProblem,
  resolveScan,
  scannedQuantity,
  scanText,
  toCents,
  useScan,
  type Scan,
  type ScanMessage,
} from "@/lib/scan";
import {
  baseQuantity,
  defaultUnit,
  entryUnit,
  formatQuantity,
  fromScaled,
  lineFields,
  priceInUnit,
  stepQuantity,
  toScaled,
  typedPrice,
  unitKey,
  type LineUnit,
} from "@/lib/units";
import { printElementInIframe } from "@/lib/printHtml";
import type {
  Account,
  BarcodeResolveResponse,
  Category,
  CheckoutOut,
  CounterCustomer,
  CounterReturnOut,
  CustomerSummary,
  ItemWithStock,
  Location,
  PaginatedResponse,
  PricedCart,
  PricedLine,
  QuickSaleOut,
  RecalledBill,
} from "@/types/api";

interface CartLine {
  key: string;
  item: ItemWithStock;
  /** Quantity and price in `unit`. */
  quantity: string;
  /** Null: the price list decides. */
  unit_price: string | null;
  unit: LineUnit;
  serials: string;
  /** Null: the system takes the earliest expiry. */
  batches?: ChosenBatches;
  /** At a counter. */
  discount?: Discount;
  /** From a scale label: always its own line. */
  isLabel?: boolean;
}

/** The record behind sales without a customer: the first choice of the list, not one more. */
const WALK_IN = "Walk-in Customer";

/** What Enter in the search box found. */
interface Lookup {
  res: BarcodeResolveResponse | null;
  /** The only item the text matches, when it is not a code. */
  only: ItemWithStock | null;
  /** Items match the text, but none for sure. */
  choose: boolean;
  /** The sale was being saved: its cart is emptied when that is done. */
  saving?: boolean;
}

/** Without a scan lookup a barcode may find an item: the unit of the code is not known then. */
function isTypedName(item: ItemWithStock, text: string): boolean {
  const typed = text.toLowerCase();
  return [item.sku, item.name, item.name_bn].some((v) => v?.toLowerCase().includes(typed));
}

type PayMethod = "cash" | "card" | "bank_transfer" | "cheque" | "other";

function newKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random()}`;
}

const splitSerials = (text: string) => text.split(/[\s,;]+/).filter(Boolean);

function isBadQuantity(line: CartLine): boolean {
  const base = exactBase(line);
  if (base === null || base === "0") return true;
  return (line.item.whole_units_only || line.item.is_serialized) && base.includes(".");
}

/** A discount as it was typed, from the two fields of a saved bill. */
function savedDiscount(percent: string | null, amount: string | null): Discount {
  if (Number(amount) > 0) return { value: trimDecimal(amount), kind: "amount" };
  return Number(percent) > 0 ? { value: trimDecimal(percent), kind: "percent" } : NO_DISCOUNT;
}

/** Lines of a bill that was on hold. Products deleted meanwhile are left out. */
function recalledLines({ cart, items }: RecalledBill, keepPrices: boolean): CartLine[] {
  return cart.lines.flatMap((line) => {
    const item = items.find((i) => i.id === line.item_id);
    if (!item) return [];
    const { entry } = line;
    return {
      key: newKey(),
      item,
      quantity: trimDecimal(entry?.quantity ?? line.quantity),
      unit_price: (keepPrices && trimDecimal(entry?.unit_price ?? line.unit_price)) || null,
      unit: entryUnit(entry),
      serials: line.serial_numbers.join(", "),
      batches: line.batches?.length
        ? Object.fromEntries(line.batches.map((b) => [b.batch_id, trimDecimal(b.quantity)]))
        : null,
      discount: savedDiscount(line.discount_percent, line.discount_amount),
      isLabel: line.is_label,
    };
  });
}

export function QuickSalePage() {
  const { hasPermission, defaultBranchId } = useAuth();
  const { symbol, companyName } = useCurrency();
  const queryClient = useQueryClient();
  const money = (v: string | number) => formatCurrency(String(v), symbol);
  const canPost = hasPermission("sales:post");
  const canScan = hasPermission("barcodes:scan");

  const [draftCart, setCart] = useState<CartLine[]>([]);
  const [customerId, setCustomerId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [method, setMethod] = useState<PayMethod>("cash");
  const [depositId, setDepositId] = useState("");
  const [tendered, setTendered] = useState("");
  const [reference, setReference] = useState("");
  const [saleKey, setSaleKey] = useState(newKey);
  const [receipt, setReceipt] = useState<QuickSaleOut | null>(null);
  // At a counter.
  const [lastDone, setLastDone] = useState<
    { id: string; sale: CheckoutOut } | { id: string; returned: CounterReturnOut } | null
  >(null);
  /** Goods that come back; products in the cart make it an exchange. */
  const [returning, setReturning] = useState<ReturnPick | null>(null);
  const [showReceipt, setShowReceipt] = useState<"new" | "copy" | null>(null);
  const [customer, setCustomer] = useState<CounterCustomer | null>(null);
  const [billDiscount, setBillDiscount] = useState<Discount>(NO_DISCOUNT);
  const [dialog, setDialog] = useState<"hold" | "held" | "return" | null>(null);
  const [notice, setNotice] = useState("");
  /** What the server calculated, per cart line: offers are shown from it. */
  const [priced, setPriced] = useState<{ byKey: Map<string, PricedLine> } | null>(null);
  const [categoryId, setCategoryId] = useState("");
  /** The line that the keys change. Nothing chosen: the last one. */
  const [chosenKey, setChosenKey] = useState("");
  const customerRef = useRef<HTMLInputElement>(null);
  const cartRef = useRef<HTMLFieldSetElement>(null);
  const receiptRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  // Where the branch has counters, a sale belongs to the open drawer of the seller and the server
  // calculates the bill. Other branches choose an account as before.
  const drawerQuery = useCurrentDrawer();
  const atCounter = drawerQuery.data?.branch_uses_drawers ?? false;
  const drawer = drawerQuery.data?.session ?? null;
  const drawerHere =
    drawer !== null && drawer.branch_id === resolveWriteBranch(defaultBranchId) ? drawer : null;
  const drawerReady =
    !drawerQuery.isLoading && (!atCounter || (drawerHere !== null && !drawerHere.is_day_over));
  const canSell = hasPermission("pos:sell") ? atCounter || canPost : canPost && !atCounter;
  const canTypePrice = !atCounter || hasPermission("sales:price_override");
  const counterSaving = useIsMutating({ mutationKey: CHECKOUT }) > 0;

  /** One more of an item; the same item in another unit is another line. */
  const addToCart = (item: ItemWithStock, quantity: string, unit: LineUnit) => {
    const isSame = (l: CartLine) =>
      l.item.id === item.id && !l.isLabel && unitKey(l.unit) === unitKey(unit);
    const added = newKey();
    setChosenKey(draftCart.find(isSame)?.key ?? added);
    setCart((c) => {
      const idx = c.findIndex(isSame);
      const sum = idx >= 0 ? addScan(c[idx], { quantity, unit }, true) : null;
      if (sum) return c.map((l, i) => (i === idx ? { ...l, quantity: sum.quantity } : l));
      return [...c, { key: added, item, quantity, unit_price: null, unit, serials: "" }];
    });
  };

  const addSerial = (item: ItemWithStock, serial: string) =>
    setCart((c) => {
      const idx = c.findIndex((l) => l.item.id === item.id && !l.unit);
      if (idx < 0) {
        const line = { key: newKey(), item, quantity: "1", unit_price: null, unit: null };
        return [...c, { ...line, serials: serial }];
      }
      const serials = [...splitSerials(c[idx].serials), serial];
      const quantity = String(Math.max(serials.length, Number(c[idx].quantity) || 0));
      return c.map((l, i) => (i === idx ? { ...l, serials: serials.join(", "), quantity } : l));
    });

  /** A code first; other text adds an item when only one matches. */
  const lookUp = async (code: string): Promise<Lookup> => {
    if (saving) return { res: null, only: null, choose: false, saving: true };
    const res = canScan ? await resolveScan(code) : null;
    const { symbology } = detectSymbology(code);
    // An unknown product barcode must not pick some item whose text happens to contain it.
    if ((res && res.status !== "unknown") || symbology !== "CODE128") {
      return { res, only: null, choose: false };
    }
    const found = await apiRequest<PaginatedResponse<ItemWithStock>>(
      `/items?page=1&page_size=48&search=${encodeURIComponent(code)}`
    );
    const usable = found.items.filter((i) => !i.is_archived);
    const exact = usable.find((i) => i.sku.toLowerCase() === code.toLowerCase());
    const single = usable.length === 1 && (canScan || isTypedName(usable[0], code));
    const only = exact ?? (single ? usable[0] : null);
    return { res, only, choose: !only && usable.length > 0 };
  };

  const onScan = (
    { res, only, choose, saving: wasSaving }: Lookup,
    code: string
  ): ScanMessage | void => {
    if (wasSaving || saving) {
      return { kind: "destructive", text: `${code}: Sale is being saved, scan again` };
    }
    if (only) {
      addToCart(only, "1", defaultUnit(only.units, "sell"));
      return;
    }
    if (choose) {
      // Typed text: keep it to choose from the list. Selected, so a scan replaces it.
      scan.setValue(code);
      setTimeout(() => searchRef.current?.select(), 0);
      return {
        kind: "destructive",
        text: `Choose the item for "${code}" below`,
        hint: true,
      };
    }
    if (!res) return { kind: "destructive", text: `No item found for "${code}"` };
    const problem = lineScanProblem(res, code);
    const item = res.item;
    if (problem || !item) return { kind: "destructive", text: problem ?? `${code} is not an item` };
    if (res.serial) {
      const serial = res.serial.serial_number;
      if (res.serial.status !== "in_stock") {
        return { kind: "destructive", text: `Serial ${serial} is not in stock` };
      }
      if (draftCart.some((l) => splitSerials(l.serials).includes(serial))) {
        return { kind: "destructive", text: `Serial ${serial} is already in the cart` };
      }
      addSerial(item, serial);
      return { kind: "success", text: `${item.sku}: serial ${serial}` };
    }
    const scanned = scannedQuantity(res);
    if (res.source === "scale") {
      const line = { key: newKey(), item, ...scanned, serials: "", isLabel: true };
      const unit_price = atCounter ? null : trimDecimal(res.unit_price) || null;
      setChosenKey(line.key);
      setCart((c) => [...c, { ...line, unit_price }]);
      const label = res.label_total ? `, label ${money(res.label_total)}` : "";
      return { kind: "success", text: `${item.sku}: ${scanText(scanned, item)}${label}` };
    }
    // A SKU says nothing about the unit, so it adds the unit the item is usually sold in.
    if (res.source === "sku") scanned.unit = defaultUnit(item.units, "sell");
    addToCart(item, scanned.quantity, scanned.unit);
    return { kind: "success", text: `${item.sku}: ${scanText(scanned, item)}` };
  };
  const scan: Scan = useScan<Lookup>({ resolve: lookUp, onScan });

  // Waits for a pause: a scanner types 13 digits, and a search for each one slows down the scan.
  const typedTerm = scan.value.trim();
  const [term, setTerm] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setTerm(typedTerm), 200);
    return () => clearTimeout(timer);
  }, [typedTerm]);
  const itemsQuery = useQuery({
    queryKey: ["items", "quick-sale", term, categoryId],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>(
        `/items?page=1&page_size=48${term ? `&search=${encodeURIComponent(term)}` : ""}${
          categoryId ? `&category_id=${categoryId}` : ""
        }`
      ),
    placeholderData: (prev) => prev,
  });
  const customersQuery = useQuery({
    queryKey: ["sales", "customers"],
    queryFn: () => apiRequest<CustomerSummary[]>("/sales/customers"),
    enabled: !drawerQuery.isLoading && !atCounter,
  });
  const categoriesQuery = useQuery({
    queryKey: ["categories"],
    queryFn: () => apiRequest<Category[]>("/categories"),
  });
  const categories = (categoriesQuery.data ?? []).filter((x) => x.is_active && !x.parent_id);
  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });
  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: canPost && !drawerQuery.isLoading && !atCounter,
  });

  const sellable = useMemo(
    () =>
      (itemsQuery.data?.items ?? []).filter(
        (i) => !i.is_archived && i.stock_status !== "archived"
      ),
    [itemsQuery.data]
  );
  const matches = sellable.slice(0, 24);
  const ownDrawer = useOwnDrawerAccount();
  const bankAccounts = moneyAccounts(accountsQuery.data, ownDrawer);

  const prices = useListPrices(
    [...matches.map((i) => i.id), ...draftCart.map((l) => l.item.id)],
    { customerId }
  );
  const cart = draftCart.map((l) =>
    l.unit_price === null
      ? { ...l, unit_price: trimDecimal(prices.find(l.item.id, l.unit)?.price) || null }
      : l
  );
  const stockProblems = useStockProblems(
    cart.map((l) => ({ item: l.item, quantity: baseQuantity(l.quantity, l.unit) })),
    locationId
  );
  const cartKeys = cart.map((l) => l.key).join(" ");
  const onPriced = useCallback(
    (result: PricedCart) => {
      const keys = cartKeys.split(" ");
      setPriced({ byKey: new Map(result.lines.map((l, i) => [keys[i], l])) });
    },
    [cartKeys]
  );
  const offerOn = (line: CartLine) => {
    const known = atCounter ? priced?.byKey.get(line.key) : undefined;
    return Number(known?.offer_discount) > 0 ? known : undefined;
  };
  const hintOn = (line: CartLine) =>
    atCounter ? priced?.byKey.get(line.key)?.offer_hint : undefined;
  const missingPrices = cart.filter((l) => !l.unit_price?.trim());

  const addItem = (item: ItemWithStock) => {
    addToCart(item, "1", defaultUnit(item.units, "sell"));
    scan.setValue("");
    if (scan.message?.hint) scan.notify(null);
    searchRef.current?.focus();
  };

  const activeLocations = (locationsQuery.data ?? []).filter((l) => l.is_active);
  // Where the API sells from when no warehouse is chosen; unknown with several and no MAIN.
  const saleLocationId =
    locationId ||
    (activeLocations.find((l) => l.code === "MAIN") ??
      (activeLocations.length === 1 ? activeLocations[0] : undefined)
    )?.id ||
    "";
  const changeLocation = (id: string) => {
    setLocationId(id);
    // Chosen batches belong to the stock of the old location.
    setCart((c) => c.map((l) => ({ ...l, batches: null })));
  };

  useOnBranchSwitch(() => changeLocation(""));

  const chooseCustomer = (found: CounterCustomer | null) => {
    setCustomer(found);
    setCustomerId(found?.id ?? "");
  };

  const updateLine = (idx: number, patch: Partial<CartLine>) =>
    setCart((c) => c.map((l, i) => (i === idx ? { ...l, ...patch } : l)));

  const total = toCents(cart.reduce((sum, l) => sum + lineAmount(l.quantity, l.unit_price), 0n));
  const totalDue = toScaled(total, 4) ?? 0n;
  const tenderedAmount = tendered ? toScaled(tendered, 4) : null;
  const change = (tenderedAmount ?? 0n) - totalDue;
  const badQuantities = cart.filter(isBadQuantity);
  // Not readable as money with 4 decimals: it would count as 0 in the total shown.
  const badPrices = cart.filter((l) => l.unit_price?.trim() && toScaled(l.unit_price, 4) === null);
  const serialProblems = cart.filter(
    (l) =>
      l.item.is_serialized &&
      String(splitSerials(l.serials).length) !== exactBase(l)
  );

  const batchProblems = cart.filter((l) => chosenProblem(l.batches ?? null, l.quantity) !== null);
  const badDiscounts = atCounter ? cart.filter((l) => badDiscount(l.discount ?? NO_DISCOUNT)) : [];

  const saleLines = (): Record<string, unknown>[] =>
    cart.map((l, idx) => {
      // At a counter only a typed price is sent; the price list decides the rest.
      const price = (atCounter ? draftCart[idx].unit_price : l.unit_price)?.trim() || undefined;
      return {
        item_id: l.item.id,
        ...lineFields(
          { unit: l.unit, quantity: l.quantity, price },
          { quantity: "quantity", price: "unit_price" }
        ),
        ...(atCounter ? discountFields(l.discount ?? NO_DISCOUNT, "discount_") : {}),
        serial_numbers: l.item.is_serialized ? splitSerials(l.serials) : [],
        batches: chosenBody(l.batches ?? null),
      };
    });

  const startNextSale = () => {
    setCart([]);
    // The next person at the counter is somebody else.
    if (atCounter) chooseCustomer(null);
    setBillDiscount(NO_DISCOUNT);
    setChosenKey("");
    setNotice("");
    setReturning(null);
    setTendered("");
    setReference("");
    setSaleKey(newKey());
  };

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
          lines: saleLines(),
        }),
      }),
    onSuccess: (data) => {
      setReceipt(data);
      startNextSale();
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["sales"] });
      queryClient.invalidateQueries({ queryKey: ["accounting"] });
      queryClient.invalidateQueries({ queryKey: ["banking"] });
      queryClient.invalidateQueries({ queryKey: ["cash"] });
    },
  });

  const toSearch = () => setTimeout(() => searchRef.current?.focus(), 0);
  const bills = useHeldBills({
    enabled: atCounter,
    onHeld: (bill) => {
      startNextSale();
      setDialog(null);
      setNotice(`The bill is on hold. Its number is ${bill.number}.`);
      toSearch();
    },
    onRecalled: (bill) => {
      const lines = recalledLines(bill, canTypePrice);
      const lost = bill.cart.lines.length - lines.length;
      startNextSale();
      setCart(lines);
      setLocationId(bill.cart.location_id ?? "");
      chooseCustomer(bill.customer);
      setBillDiscount(savedDiscount(bill.cart.bill_discount_percent, bill.cart.bill_discount_amount));
      setDialog(null);
      if (lost > 0) setNotice(`${lost} product(s) of this bill were deleted and are missing.`);
      toSearch();
    },
  });

  const saving = saleMut.isPending || counterSaving || bills.hold.isPending;

  const canReturn = atCounter && hasPermission("pos:return");

  const cartReady =
    canSell &&
    drawerReady &&
    cart.length > 0 &&
    // A scan on its way belongs to this sale.
    !scan.busy &&
    badQuantities.length === 0 &&
    badPrices.length === 0 &&
    badDiscounts.length === 0 &&
    missingPrices.length === 0 &&
    !prices.pending &&
    serialProblems.length === 0 &&
    batchProblems.length === 0;
  const canCheckout =
    cartReady &&
    totalDue > 0n &&
    (!tendered || (tenderedAmount !== null && change >= 0n)) &&
    !saving;

  const canHold =
    bills.allowed &&
    !returning &&
    cart.length > 0 &&
    !scan.busy &&
    !saving &&
    badQuantities.length === 0 &&
    badPrices.length === 0 &&
    badDiscounts.length === 0 &&
    !badDiscount(billDiscount);
  const heldBody = () => ({
    customer_id: customerId || null,
    location_id: locationId || null,
    lines: saleLines().map((line, idx) => ({ ...line, is_label: cart[idx].isLabel ?? false })),
    ...discountFields(billDiscount, "bill_discount_"),
  });

  const found = cart.findIndex((l) => l.key === chosenKey);
  const chosen = found >= 0 ? found : cart.length - 1;
  const chosenLine = cart[chosen];
  const stepLine = (idx: number, step: 1n | -1n) => {
    const quantity = stepQuantity(cart[idx].quantity, step);
    if (quantity) updateLine(idx, { quantity });
    else removeLine(idx);
  };
  const removeLine = (idx: number) => {
    setChosenKey((cart[idx + 1] ?? cart[idx - 1])?.key ?? "");
    setCart((c) => c.filter((_, i) => i !== idx));
  };
  const quantityField = () =>
    cartRef.current?.querySelector<HTMLInputElement>("[data-chosen] [data-quantity]");
  useEffect(() => {
    cartRef.current?.querySelector("[data-chosen]")?.scrollIntoView({ block: "nearest" });
  }, [chosenKey]);

  const closeReceipt = () => {
    setShowReceipt(null);
    toSearch();
  };
  const openHold = () => {
    bills.hold.reset();
    if (canHold) setDialog("hold");
  };
  const openHeld = () => {
    bills.remove.reset();
    if (!saving) setDialog("held");
  };
  useShortcuts(
    atCounter
      ? {
          F2: () => searchRef.current?.select(),
          F3: () => customerRef.current?.focus(),
          F4: bills.allowed ? openHold : undefined,
          F6: bills.allowed ? openHeld : undefined,
          F7: () => quantityField()?.select(),
          Escape: () => {
            scan.setValue("");
            searchRef.current?.focus();
          },
        }
      : {}
  );
  /** Keys for the lines, while the search box is empty. */
  const onLineKey = (e: KeyboardEvent) => {
    if (!atCounter || !chosenLine || saving || scan.value !== "") return;
    if (e.target !== searchRef.current || e.ctrlKey || e.altKey || e.shiftKey) return;
    const keys: Record<string, () => void> = {
      ArrowUp: () => setChosenKey(cart[Math.max(0, chosen - 1)].key),
      ArrowDown: () => setChosenKey(cart[Math.min(cart.length - 1, chosen + 1)].key),
      Delete: () => removeLine(chosen),
      // The number block only: scanners type a plus too.
      NumpadAdd: () => stepLine(chosen, 1n),
      NumpadSubtract: () => stepLine(chosen, -1n),
    };
    const action = keys[e.code];
    if (!action) return;
    e.preventDefault();
    action();
  };

  if (drawerQuery.isLoading) return null;
  if (drawerQuery.isError) return <Alert variant="destructive">{drawerQuery.error.message}</Alert>;
  if (!canSell) {
    return (
      <Alert variant="destructive">
        {atCounter || !hasPermission("pos:sell")
          ? "You do not have the right to sell at the counter. Ask the owner."
          : "This branch has no counter yet. A manager must add one before you can sell."}
      </Alert>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="flex items-center gap-2 text-2xl font-semibold">
          <ShoppingBag className="h-6 w-6" /> Quick Sale
        </h1>
        {atCounter && (
          <div className="flex flex-wrap gap-2">
            {canReturn && !returning && (
              <Button
                variant="outline"
                disabled={saving || !drawerReady}
                onClick={() => setDialog("return")}
              >
                <CornerDownLeft className="mr-2 h-4 w-4" /> Return / exchange
              </Button>
            )}
            {lastDone && (
              <Button variant="outline" disabled={saving} onClick={() => setShowReceipt("copy")}>
                <ReceiptText className="mr-2 h-4 w-4" /> Last receipt
              </Button>
            )}
            {bills.allowed && (
              <>
                <Button variant="outline" disabled={!canHold} onClick={openHold}>
                  <Pause className="mr-2 h-4 w-4" /> Hold bill
                  <Key name="F4" />
                </Button>
                <Button variant="outline" disabled={saving} onClick={openHeld}>
                  <Undo2 className="mr-2 h-4 w-4" /> On hold
                  {(bills.list.data?.length ?? 0) > 0 && ` (${bills.list.data?.length})`}
                  <Key name="F6" />
                </Button>
              </>
            )}
          </div>
        )}
      </div>
      {notice && (
        <Alert role="status" className="flex items-center justify-between gap-2">
          <span>{notice}</span>
          <Button size="sm" variant="ghost" onClick={() => setNotice("")}>
            Close
          </Button>
        </Alert>
      )}
      {atCounter &&
        (drawerHere ? (
          drawerHere.is_day_over ? (
            <Alert variant="warning">
              The shop day of your cash drawer is over.{" "}
              <Link to="/cash-drawer" className="underline">
                Count and close it
              </Link>
              , then open it again.
            </Alert>
          ) : (
            <p className="text-sm text-muted-foreground">
              Counter {drawerHere.counter_code}, shop day {dayText(drawerHere.business_date)}.{" "}
              <Link to="/cash-drawer" className="text-primary underline">
                Cash drawer
              </Link>
            </p>
          )
        ) : (
          <Alert variant="warning">
            Open your cash drawer before you sell.{" "}
            <Link to="/cash-drawer" className="underline">
              Open drawer
            </Link>
          </Alert>
        ))}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
        <div className="min-w-0 space-y-4">
          <Card>
            <CardContent className="space-y-3 pt-6">
              <div onKeyDown={onLineKey}>
                <ScanBox
                  scan={scan}
                  inputRef={searchRef}
                  autoFocus
                  label="Scan a barcode, or type a SKU or name"
                  placeholder="Scan barcode / type SKU or name, Enter to add"
                />
              </div>
              <ScanNotice scan={scan} />
              {categories.length > 1 && (
                <div role="group" aria-label="Category" className="flex gap-2 overflow-x-auto pb-1">
                  {[{ id: "", name: "All" }, ...categories].map((x) => (
                    <Button
                      key={x.id}
                      type="button"
                      size="sm"
                      variant={x.id === categoryId ? "default" : "outline"}
                      aria-pressed={x.id === categoryId}
                      className="shrink-0"
                      onClick={() => {
                        setCategoryId(x.id);
                        toSearch();
                      }}
                    >
                      {x.name}
                    </Button>
                  ))}
                </div>
              )}
              <fieldset
                disabled={saving}
                className={`grid min-w-0 grid-cols-2 gap-2 disabled:opacity-60 sm:grid-cols-3 xl:grid-cols-4 ${
                  atCounter ? "max-h-72 overflow-y-auto" : ""
                }`}
              >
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
              </fieldset>
            </CardContent>
          </Card>

          <Card>
            <fieldset ref={cartRef} disabled={saving} className="min-w-0 disabled:opacity-60">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="min-w-32">Item</TableHead>
                    <TableHead className="w-36 text-center">Qty</TableHead>
                    <TableHead className="w-32">Price (incl. VAT)</TableHead>
                    {atCounter && <TableHead className="w-32">Discount</TableHead>}
                    <TableHead className="text-right">Amount</TableHead>
                    <TableHead className="w-10" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {cart.length === 0 && (
                    <TableRow>
                      <TableCell colSpan={atCounter ? 6 : 5} className="text-center text-muted-foreground">
                        Cart is empty.
                      </TableCell>
                    </TableRow>
                  )}
                  {cart.map((l, idx) => (
                    <TableRow
                      key={l.key}
                      data-chosen={atCounter && idx === chosen ? "" : undefined}
                      className={atCounter && idx === chosen ? "bg-accent/60" : undefined}
                      onClick={() => setChosenKey(l.key)}
                    >
                      <TableCell>
                        <div className="font-medium">{l.item.name}</div>
                        <div className="font-mono text-xs text-muted-foreground">{l.item.sku}</div>
                        {offerOn(l) && <Badge variant="success">{offerOn(l)?.offer_name}</Badge>}
                        {hintOn(l) && <Badge variant="warning">{hintOn(l)}</Badge>}
                        <StockWarning problem={stockProblems.get(l.item.id)} />
                        {tracksBatches(l.item) && (
                          <StockBatchChooser
                            itemId={l.item.id}
                            locationId={saleLocationId}
                            expired="hide"
                            chosen={l.batches ?? null}
                            onChange={(batches) => updateLine(idx, { batches })}
                            quantity={l.quantity}
                            unit={l.unit}
                            baseUnit={l.item.unit_of_measure}
                          />
                        )}
                        {l.item.is_serialized && (
                          <Input
                            className="mt-1 h-8 text-xs"
                            aria-label={`Serial numbers of ${l.item.sku}`}
                            placeholder={`${exactBase(l) ?? "?"} serial number(s), comma separated`}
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
                            aria-label={`One less ${l.item.sku}`}
                            onClick={() => stepLine(idx, -1n)}
                          >
                            <Minus className="h-3 w-3" />
                          </Button>
                          <Input
                            className="h-8 w-16 px-1 text-center"
                            inputMode="decimal"
                            aria-label={`Quantity of ${l.item.sku}`}
                            aria-invalid={isBadQuantity(l)}
                            data-quantity
                            value={l.quantity}
                            onChange={(e) => updateLine(idx, { quantity: e.target.value })}
                            onKeyDown={(e) => {
                              if (e.key === "Enter" && !e.ctrlKey) searchRef.current?.focus();
                            }}
                          />
                          <Button
                            size="icon"
                            variant="outline"
                            className="h-8 w-8"
                            aria-label={`One more ${l.item.sku}`}
                            onClick={() =>
                              updateLine(idx, { quantity: stepQuantity(l.quantity, 1n) ?? "1" })
                            }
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
                              batches: null,
                              unit_price:
                                draftCart[idx].unit_price === null
                                  ? null
                                  : priceInUnit(l.unit_price, l.unit, unit),
                            })
                          }
                        />
                      </TableCell>
                      <TableCell>
                        {canTypePrice ? (
                          <>
                            <Input
                              className="h-8"
                              inputMode="decimal"
                              aria-label={`Price of ${l.item.sku}`}
                              value={l.unit_price ?? ""}
                              placeholder={prices.pending ? "..." : "Enter price"}
                              onChange={(e) => updateLine(idx, { unit_price: e.target.value })}
                            />
                            <ListPriceHint
                              listed={prices.find(l.item.id, l.unit)}
                              price={l.unit_price}
                              quantity={l.quantity}
                              typed={draftCart[idx].unit_price !== null}
                              symbol={symbol}
                              onUse={() => updateLine(idx, { unit_price: null })}
                            />
                          </>
                        ) : (
                          <span className="tabular-nums">
                            {l.unit_price ? money(l.unit_price) : prices.pending ? "..." : "No price"}
                          </span>
                        )}
                      </TableCell>
                      {atCounter && (
                        <TableCell>
                          {offerOn(l)?.extra_discount_allowed === false && !l.discount?.value ? (
                            <span className="text-xs text-muted-foreground">Offer only</span>
                          ) : (
                            <DiscountInput
                              label={`Discount on ${l.item.sku}`}
                              value={l.discount ?? NO_DISCOUNT}
                              onChange={(discount) => updateLine(idx, { discount })}
                            />
                          )}
                        </TableCell>
                      )}
                      <TableCell className="text-right tabular-nums">
                        {money(toCents(lineAmount(l.quantity, l.unit_price)))}
                        {offerOn(l) && (
                          <div className="text-xs text-emerald-700">
                            -{money(offerOn(l)?.offer_discount ?? "0")}
                          </div>
                        )}
                      </TableCell>
                      <TableCell>
                        <Button
                          size="icon"
                          variant="ghost"
                          className="h-8 w-8"
                          aria-label={`Remove ${l.item.sku}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            removeLine(idx);
                          }}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </fieldset>
          </Card>
        </div>

        <Card className="h-fit lg:sticky lg:top-4">
          <CardHeader>
            <CardTitle>
              {!returning ? "Checkout" : cart.length > 0 ? "Exchange" : "Return"}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <fieldset disabled={saving} className="min-w-0 space-y-3">
              <div className="space-y-1">
                <Label>
                  Customer
                  {atCounter && !customer && !returning && <Key name="F3" />}
                </Label>
                {returning ? (
                  <p className="rounded-md border bg-accent/40 px-3 py-2 font-medium">
                    {customer?.name}
                  </p>
                ) : atCounter ? (
                  <CustomerFinder
                    value={customer}
                    onChange={chooseCustomer}
                    inputRef={customerRef}
                  />
                ) : (
                  <PartyQuickAddSelect partyType="customer" value={customerId} onChange={(v) => setCustomerId(v)}>
                    <option value="">{WALK_IN}</option>
                    {(customersQuery.data ?? [])
                      .filter((c) => !c.recipient.is_archived && c.recipient.name !== WALK_IN)
                      .map((c) => (
                        <option key={c.recipient.id} value={c.recipient.id}>
                          {c.recipient.name}
                        </option>
                      ))}
                  </PartyQuickAddSelect>
                )}
              </div>
              {(!atCounter || activeLocations.length > 1) && (
                <div className="space-y-1">
                  <Label>Warehouse</Label>
                  <LocationQuickAddSelect value={locationId} onChange={changeLocation}>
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
              )}
              {badQuantities.length > 0 && (
                <Alert variant="destructive">
                  Check the quantity of: {badQuantities.map((l) => l.item.sku).join(", ")}
                </Alert>
              )}
              {badPrices.length > 0 && (
                <Alert variant="destructive">
                  Check the price of: {badPrices.map((l) => l.item.sku).join(", ")} (at most 4
                  decimals)
                </Alert>
              )}
              {serialProblems.length > 0 && (
                <Alert variant="destructive">
                  Enter exactly one serial number per unit for:{" "}
                  {serialProblems.map((l) => l.item.sku).join(", ")}
                </Alert>
              )}
              {batchProblems.length > 0 && (
                <Alert variant="destructive">
                  The chosen batches do not add up to the quantity of:{" "}
                  {batchProblems.map((l) => l.item.sku).join(", ")}
                </Alert>
              )}
              {missingPrices.length > 0 && !prices.pending && (
                <Alert variant="destructive">
                  {canTypePrice ? "Enter a price for" : "Not in the Price List"}: {missingPrices.map((l) => l.item.sku).join(", ")}
                </Alert>
              )}
              {badDiscounts.length > 0 && (
                <Alert variant="destructive">
                  Check the discount of: {badDiscounts.map((l) => l.item.sku).join(", ")}
                </Alert>
              )}
              {returning ? (
                <ReturnCheckout
                  key={saleKey}
                  pick={returning}
                  lines={
                    cart.length === 0 && drawerReady && !scan.busy
                      ? []
                      : cartReady
                        ? saleLines()
                        : null
                  }
                  locationId={locationId}
                  billDiscount={billDiscount}
                  onBillDiscount={setBillDiscount}
                  onPriced={onPriced}
                  onChangeGoods={() => setDialog("return")}
                  onStop={() => {
                    setReturning(null);
                    chooseCustomer(null);
                  }}
                  onDone={(returned) => {
                    setLastDone({ id: returned.sales_return.id, returned });
                    setShowReceipt("new");
                    startNextSale();
                  }}
                />
              ) : atCounter ? (
                <CounterCheckout
                  key={saleKey}
                  lines={cartReady ? saleLines() : null}
                  customerId={customerId}
                  locationId={locationId}
                  billDiscount={billDiscount}
                  onBillDiscount={setBillDiscount}
                  onPriced={onPriced}
                  onDone={(sale) => {
                    setLastDone({ id: sale.invoice.id, sale });
                    setShowReceipt("new");
                    startNextSale();
                  }}
                />
              ) : (
                <>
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
                      <Label htmlFor="payment-reference">Reference</Label>
                      <Input
                        id="payment-reference"
                        maxLength={64}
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
                      placeholder={totalDue > 0n ? total : "0"}
                      value={tendered}
                      onChange={(e) => setTendered(e.target.value)}
                    />
                    {tenderedAmount !== null && (
                      <p
                        className={`text-sm ${change < 0n ? "text-destructive" : "text-muted-foreground"}`}
                      >
                        {change < 0n
                          ? `Short by ${money(fromScaled(-change, 4))}`
                          : `Change due: ${money(fromScaled(change, 4))}`}
                      </p>
                    )}
                  </div>
                  <SaleError
                    error={saleMut.error}
                    pending={saving || !canCheckout}
                    onApprove={saleMut.mutate}
                  />
                  <Button
                    className="h-12 w-full text-base"
                    disabled={!canCheckout}
                    onClick={() => saleMut.mutate(undefined)}
                  >
                    {saving ? "Processing…" : `Complete sale ${totalDue > 0n ? money(total) : ""}`}
                  </Button>
                </>
              )}
              {cart.length > 0 && (
                <Button
                  variant="ghost"
                  className="w-full"
                  onClick={() => {
                    setCart([]);
                    setBillDiscount(NO_DISCOUNT);
                  }}
                >
                  Clear cart
                </Button>
              )}
            </fieldset>
          </CardContent>
        </Card>
      </div>

      {atCounter && (
        <p className="hidden text-xs text-muted-foreground lg:block">
          In the empty search box: up and down choose a line, + and - of the number block change its
          quantity, Delete removes it. F7 types a quantity, F2 or Esc goes back to the search box.
        </p>
      )}

      {lastDone &&
        showReceipt &&
        ("sale" in lastDone ? (
          <CheckoutReceipt
            key={lastDone.id + showReceipt}
            sale={lastDone.sale}
            isCopy={showReceipt === "copy"}
            onClose={closeReceipt}
          />
        ) : (
          <ReturnReceipt
            key={lastDone.id + showReceipt}
            done={lastDone.returned}
            isCopy={showReceipt === "copy"}
            onClose={closeReceipt}
          />
        ))}
      {dialog === "return" && (
        <ReturnGoodsDialog
          bill={returning?.bill ?? null}
          onClose={() => {
            setDialog(null);
            toSearch();
          }}
          onPicked={(pick) => {
            const { customer_id: id, customer_name: name } = pick.bill.invoice;
            setReturning(pick);
            // The new goods of an exchange are for the same customer, at their prices.
            chooseCustomer({ id, name, phone: null });
            setNotice("");
            setDialog(null);
            toSearch();
          }}
        />
      )}
      {dialog === "hold" && (
        <HoldDialog
          body={heldBody()}
          hold={bills.hold}
          onClose={() => {
            setDialog(null);
            toSearch();
          }}
        />
      )}
      {dialog === "held" && (
        <HeldBillsDialog
          bills={bills}
          cartInUse={cart.length > 0 || returning !== null}
          onClose={() => {
            setDialog(null);
            toSearch();
          }}
        />
      )}
      <Dialog open={!!receipt} onOpenChange={(o) => !o && setReceipt(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Sale complete</DialogTitle>
          </DialogHeader>
          {receipt && (
            <div ref={receiptRef}>
              <div className="w-full space-y-3 font-mono text-sm">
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
                    <span>
                      Paid (
                      {receipt.payment.payment_method.replace("_", " ")}
                      )
                    </span>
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

/** The key that does the same as the button; only where there is a keyboard. */
function Key({ name }: { name: string }) {
  return (
    <kbd className="ml-2 hidden rounded border px-1 text-[10px] font-normal opacity-70 lg:inline">
      {name}
    </kbd>
  );
}
