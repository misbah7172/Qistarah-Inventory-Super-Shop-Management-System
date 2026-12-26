import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, History, Lock, LockOpen, Tags, Upload, Users } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { CategoryOptions } from "@/components/common/CatalogueBits";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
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
import {
  PriceConflicts,
  PriceGroupsDialog,
  PriceHistoryDialog,
  PriceImportDialog,
} from "@/features/prices/PriceDialogs";
import { ApiError, apiRequest, downloadApiFile } from "@/lib/api";
import { useCanSeeCosts } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import { businessToday, trimDecimal, usePriceTiers } from "@/lib/prices";
import type {
  Category,
  PaginatedResponse,
  PriceCell,
  PriceItem,
  PriceConflictList,
  PriceSaveResult,
} from "@/types/api";

const PAGE_SIZE = 50;
/** Rows of one save; the API takes at most 500. */
const MAX_CHANGES = 500;

interface Edit {
  item: PriceItem;
  cell: PriceCell;
  price: string;
  min_price: string;
}

const editKey = (item: PriceItem, cell: PriceCell) => `${item.item_id}|${cell.unit_code}`;

export function PricesPage() {
  const { hasPermission, branches } = useAuth();
  const { symbol } = useCurrency();
  const canSeeCosts = useCanSeeCosts();
  const queryClient = useQueryClient();
  const canManage = hasPermission("prices:manage");
  const canWrite = hasPermission("prices:write");
  const today = businessToday();

  const [tierId, setTierId] = useState("");
  /** Empty = head office. */
  const [branchId, setBranchId] = useState("");
  const [day, setDay] = useState(today);
  const [categoryId, setCategoryId] = useState("");
  const [search, setSearch] = useState("");
  const [term, setTerm] = useState("");
  const [page, setPage] = useState(1);
  const [edits, setEdits] = useState<Map<string, Edit>>(new Map());
  const [saved, setSaved] = useState<PriceSaveResult | null>(null);
  const [historyOf, setHistoryOf] = useState<PriceItem | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [groupsOpen, setGroupsOpen] = useState(false);
  const [exportError, setExportError] = useState("");
  // The same key until the changes differ: sending a save twice stores it once.
  const saveKey = useRef(crypto.randomUUID());

  useEffect(() => {
    const timer = setTimeout(() => {
      setTerm(search.trim());
      setPage(1);
    }, 300);
    return () => clearTimeout(timer);
  }, [search]);

  const tiersQuery = usePriceTiers();
  const tiers = tiersQuery.data ?? [];
  const retail = tiers.find((t) => t.code === "retail");
  const tier = tierId || retail?.id || "";
  const categoriesQuery = useQuery({
    queryKey: ["categories"],
    queryFn: () => apiRequest<Category[]>("/categories"),
  });

  const filters = new URLSearchParams();
  if (tier) filters.set("tier_id", tier);
  if (branchId) filters.set("branch_id", branchId);
  if (categoryId) filters.set("category_id", categoryId);
  if (term) filters.set("search", term);
  const listParams = new URLSearchParams(filters);
  listParams.set("on_date", day);
  listParams.set("page", String(page));
  listParams.set("page_size", String(PAGE_SIZE));

  const pricesQuery = useQuery({
    queryKey: ["prices", "list", listParams.toString()],
    queryFn: () => apiRequest<PaginatedResponse<PriceItem>>(`/prices?${listParams}`),
    enabled: Boolean(tier) && Boolean(day),
    placeholderData: keepPreviousData,
  });
  const items = pricesQuery.data?.items ?? [];
  const total = pricesQuery.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  // Old rows of another group, branch or day must not be edited.
  const stale = pricesQuery.isPlaceholderData;

  const saveMut = useMutation<PriceSaveResult, ApiError>({
    mutationFn: () =>
      apiRequest<PriceSaveResult>("/prices/bulk", {
        method: "PUT",
        headers: { "Idempotency-Key": saveKey.current },
        body: JSON.stringify({
          rows: [...edits.values()].map(({ item, cell, price, min_price }) => ({
            item_id: item.item_id,
            unit_code: cell.unit_code,
            tier_id: tier,
            branch_id: branchId || null,
            price: price.trim() || null,
            min_price: price.trim() ? min_price.trim() || null : null,
            effective_from: day,
            expected_price: cell.own_price,
            expected_min_price: cell.min_price,
            expected_unit_factor: cell.is_base_unit ? null : cell.unit_factor,
          })),
        }),
      }),
    onSuccess: (result) => {
      setSaved(result);
      changeEdits(new Map());
      queryClient.invalidateQueries({ queryKey: ["prices"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
    },
  });

  const lockMut = useMutation<PriceConflictList, ApiError, PriceItem>({
    mutationFn: (item) =>
      apiRequest<PriceConflictList>(`/prices/items/${item.item_id}/lock`, {
        method: "PUT",
        body: JSON.stringify({ price_locked: !item.price_locked }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["prices"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
    },
  });

  function changeEdits(next: Map<string, Edit>) {
    saveKey.current = crypto.randomUUID();
    setEdits(next);
  }

  const changeCell = (item: PriceItem, cell: PriceCell, patch: Partial<Edit>) => {
    const key = editKey(item, cell);
    const start = {
      price: trimDecimal(cell.own_price),
      min_price: trimDecimal(cell.min_price),
    };
    const next = { item, cell, ...start, ...edits.get(key), ...patch };
    const map = new Map(edits);
    if (next.price.trim() === start.price && next.min_price.trim() === start.min_price) {
      map.delete(key);
    } else {
      map.set(key, next);
    }
    setSaved(null);
    saveMut.reset();
    changeEdits(map);
  };

  /** Edits belong to one group, branch and day. */
  const switchTo = (apply: () => void) => {
    if (edits.size > 0 && !window.confirm("Discard the prices you have not saved?")) return;
    changeEdits(new Map());
    setSaved(null);
    saveMut.reset();
    setPage(1);
    apply();
  };

  const isPast = day < today;
  const mayEdit = !isPast && !stale && (branchId ? canWrite : canManage);
  const branch = branches.find((b) => b.id === branchId);

  const exportCsv = async () => {
    setExportError("");
    try {
      await downloadApiFile(`/prices/export?${filters}`, "prices.csv");
    } catch (error) {
      setExportError(error instanceof Error ? error.message : "Export failed");
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Tags className="h-5 w-5" />
            Price List
          </h1>
          <p className="text-sm text-muted-foreground">All prices include VAT.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {canManage && (
            <Button variant="outline" onClick={() => setGroupsOpen(true)}>
              <Users className="h-4 w-4" />
              Price Groups
            </Button>
          )}
          <Button variant="outline" onClick={exportCsv}>
            <Download className="h-4 w-4" />
            Export CSV
          </Button>
          {canWrite && (
            <Button variant="outline" onClick={() => setImportOpen(true)}>
              <Upload className="h-4 w-4" />
              Import CSV
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <div className="space-y-1">
          <Label htmlFor="price-tier">Price group</Label>
          <Select
            id="price-tier"
            value={tier}
            onChange={(e) => {
              const next = e.target.value;
              switchTo(() => setTierId(next));
            }}
          >
            {tiers.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </Select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="price-branch">Prices of</Label>
          <Select
            id="price-branch"
            value={branchId}
            onChange={(e) => {
              const next = e.target.value;
              switchTo(() => setBranchId(next));
            }}
          >
            <option value="">Head office (all branches)</option>
            {branches.map((b) => (
              <option key={b.id} value={b.id}>
                {b.code} - {b.name}
              </option>
            ))}
          </Select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="price-day">Prices from</Label>
          <Input
            id="price-day"
            type="date"
            value={day}
            onChange={(e) => {
              const next = e.target.value;
              if (next) switchTo(() => setDay(next));
            }}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="price-category">Category</Label>
          <Select
            id="price-category"
            value={categoryId}
            onChange={(e) => {
              setCategoryId(e.target.value);
              setPage(1);
            }}
          >
            <option value="">All categories</option>
            <CategoryOptions categories={categoriesQuery.data ?? []} />
          </Select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="price-search">Search</Label>
          <Input
            id="price-search"
            placeholder="SKU or name"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
      </div>

      {isPast && <Alert>Past prices can be viewed, not changed.</Alert>}
      {day > today && <Alert>New prices will start on {day}.</Alert>}
      {branchId && (
        <p className="text-sm text-muted-foreground">
          Leave a price empty to use the head-office price in {branch?.name ?? "this branch"}.
        </p>
      )}
      {canSeeCosts && (
        <p className="text-sm text-muted-foreground">
          A blank minimum uses the grey amount, taken from the next price that applies; enter 0
          for no minimum.
        </p>
      )}
      {pricesQuery.isError && <Alert variant="destructive">{pricesQuery.error.message}</Alert>}
      {lockMut.isError && <Alert variant="destructive">{lockMut.error.message}</Alert>}
      {exportError && <Alert variant="destructive">{exportError}</Alert>}
      {saveMut.isError && (
        <Alert variant="destructive">
          <p>Nothing was saved. {saveMut.error.message}</p>
          {saveMut.error.status === 409 && (
            <Button
              className="mt-2"
              size="sm"
              variant="outline"
              onClick={() => {
                changeEdits(new Map());
                saveMut.reset();
                queryClient.invalidateQueries({ queryKey: ["prices"] });
              }}
            >
              Discard my changes and reload
            </Button>
          )}
        </Alert>
      )}
      {lockMut.data && lockMut.data.conflicts.length + lockMut.data.other_conflicts > 0 && (
        <Alert>
          <PriceConflicts result={lockMut.data} />
        </Alert>
      )}
      {saved && (
        <Alert>
          <p>
            {saved.changed} {saved.changed === 1 ? "price" : "prices"} saved.
          </p>
          <PriceConflicts result={saved} />
        </Alert>
      )}

      <Card>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Item</TableHead>
                <TableHead>Unit</TableHead>
                <TableHead className="w-40 text-right">Price ({symbol})</TableHead>
                {canSeeCosts && (
                  <TableHead className="w-36 text-right">Minimum ({symbol})</TableHead>
                )}
                <TableHead>Used in sales</TableHead>
                <TableHead>Dates</TableHead>
                <TableHead className="w-24 text-right" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.length === 0 && (
                <TableRow>
                  <TableCell
                    colSpan={canSeeCosts ? 7 : 6}
                    className="py-8 text-center text-muted-foreground"
                  >
                    {pricesQuery.isPending ? "Loading..." : "No items found."}
                  </TableCell>
                </TableRow>
              )}
              {items.flatMap((item) => {
                const cells = item.units.filter((u) => u.is_active || u.own_price !== null);
                return cells.map((cell, index) => {
                  const edit = edits.get(editKey(item, cell));
                  // The price of a unit that is switched off can still be removed.
                  const editable =
                    mayEdit &&
                    (cell.is_active || cell.own_price !== null) &&
                    !item.branch_prices_locked;
                  return (
                    <TableRow
                      key={editKey(item, cell)}
                      className={edit ? "bg-amber-50 dark:bg-amber-950/30" : undefined}
                    >
                      <TableCell>
                        {index === 0 && (
                          <>
                            <div className="font-medium">{item.name}</div>
                            <div className="font-mono text-xs text-muted-foreground">
                              {item.sku}
                            </div>
                            {(branchId ? item.branch_prices_locked : item.price_locked) && (
                              <Badge variant="outline" className="mt-1 gap-1">
                                <Lock className="h-3 w-3" />
                                {branchId ? "Locked by head office" : "Branches locked"}
                              </Badge>
                            )}
                          </>
                        )}
                      </TableCell>
                      <TableCell className="text-sm">
                        {cell.unit_code}
                        {!cell.is_base_unit && (
                          <span className="text-xs text-muted-foreground">
                            {" "}
                            ({formatNumber(cell.unit_factor)} {item.unit_of_measure})
                          </span>
                        )}
                        {!cell.is_active && (
                          <div className="text-xs text-muted-foreground">Switched off</div>
                        )}
                      </TableCell>
                      <TableCell>
                        <Input
                          aria-label={`Price of ${item.sku} per ${cell.unit_code}`}
                          type="number"
                          min="0"
                          step="any"
                          className="h-8 text-right font-mono text-sm"
                          disabled={!editable}
                          placeholder={trimDecimal(cell.price) || "No price"}
                          value={edit?.price ?? trimDecimal(cell.own_price)}
                          onChange={(e) => changeCell(item, cell, { price: e.target.value })}
                        />
                      </TableCell>
                      {canSeeCosts && (
                        <TableCell>
                          <Input
                            aria-label={`Minimum price of ${item.sku} per ${cell.unit_code}`}
                            type="number"
                            min="0"
                            step="any"
                            className="h-8 text-right font-mono text-sm"
                            disabled={!editable || !(edit?.price ?? cell.own_price)}
                            placeholder={trimDecimal(cell.effective_min_price) || "None"}
                            value={edit?.min_price ?? trimDecimal(cell.min_price)}
                            onChange={(e) =>
                              changeCell(item, cell, { min_price: e.target.value })
                            }
                          />
                        </TableCell>
                      )}
                      <TableCell className="text-sm">
                        <PriceOrigin
                          cell={cell}
                          tierName={
                            cell.source_tier_id === tier
                              ? null
                              : (tiers.find((t) => t.id === cell.source_tier_id)?.name ?? "Other")
                          }
                          inBranch={Boolean(branchId)}
                          symbol={symbol}
                        />
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {cell.effective_from && cell.effective_from > "2000-01-01" && (
                          <div>
                            {cell.own_price === null ? "Ended" : "Since"} {cell.effective_from}
                          </div>
                        )}
                        {cell.next_from && (
                          <div>
                            {cell.next_price === null
                              ? "Ends"
                              : `${formatCurrency(cell.next_price, symbol)} from`}{" "}
                            {cell.next_from}
                          </div>
                        )}
                      </TableCell>
                      <TableCell className="text-right">
                        {index === 0 && (
                          <div className="inline-flex gap-1">
                            <Button
                              size="sm"
                              variant="ghost"
                              title="Price history"
                              aria-label={`Price history of ${item.sku}`}
                              onClick={() => setHistoryOf(item)}
                            >
                              <History className="h-3.5 w-3.5" />
                            </Button>
                            {canManage && (
                              <Button
                                size="sm"
                                variant="ghost"
                                disabled={lockMut.isPending}
                                title={
                                  item.price_locked
                                    ? "Let branches set their own price"
                                    : "Same price in all branches"
                                }
                                aria-label={
                                  item.price_locked
                                    ? `Unlock branch prices of ${item.sku}`
                                    : `Lock branch prices of ${item.sku}`
                                }
                                onClick={() => lockMut.mutate(item)}
                              >
                                {item.price_locked ? (
                                  <LockOpen className="h-3.5 w-3.5" />
                                ) : (
                                  <Lock className="h-3.5 w-3.5" />
                                )}
                              </Button>
                            )}
                          </div>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                });
              })}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Button
            size="sm"
            variant="outline"
            disabled={page <= 1}
            onClick={() => setPage(page - 1)}
          >
            Previous
          </Button>
          Page {page} of {pages} ({total} items)
          <Button
            size="sm"
            variant="outline"
            disabled={page >= pages}
            onClick={() => setPage(page + 1)}
          >
            Next
          </Button>
        </div>
        {edits.size > 0 && (
          <div className="flex items-center gap-2">
            {edits.size > MAX_CHANGES && (
              <span className="text-sm text-destructive">
                Save at most {MAX_CHANGES} prices at a time
              </span>
            )}
            <Button
              variant="outline"
              onClick={() => {
                changeEdits(new Map());
                saveMut.reset();
              }}
            >
              Discard
            </Button>
            <Button
              disabled={saveMut.isPending || stale || edits.size > MAX_CHANGES}
              onClick={() => saveMut.mutate()}
            >
              {saveMut.isPending
                ? "Saving..."
                : `Save ${edits.size} ${edits.size === 1 ? "price" : "prices"}`}
            </Button>
          </div>
        )}
      </div>

      <PriceHistoryDialog item={historyOf} onClose={() => setHistoryOf(null)} />
      <PriceImportDialog open={importOpen} onClose={() => setImportOpen(false)} />
      <PriceGroupsDialog open={groupsOpen} onClose={() => setGroupsOpen(false)} />
    </div>
  );
}

interface PriceOriginProps {
  cell: PriceCell;
  /** Price group the price comes from when it is not the chosen one. */
  tierName: string | null;
  inBranch: boolean;
  symbol: string;
}

function PriceOrigin({ cell, tierName, inBranch, symbol }: PriceOriginProps) {
  if (cell.price === null) return <span className="text-muted-foreground">No price</span>;
  return (
    <div className="flex flex-wrap items-center gap-1">
      <span className="font-mono">{formatCurrency(cell.price, symbol)}</span>
      {cell.calculated && <Badge variant="secondary">Calculated</Badge>}
      {inBranch && cell.source === "head_office" && <Badge variant="outline">Head office</Badge>}
      {tierName && <Badge variant="outline">{tierName}</Badge>}
    </div>
  );
}
