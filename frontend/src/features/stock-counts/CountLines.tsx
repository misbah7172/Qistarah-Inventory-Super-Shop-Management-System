import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { countGet } from "@/features/stock-counts/countApi";
import { Pager } from "@/features/stock-counts/Pager";
import type { CountLine, PaginatedResponse, StockCountDetail } from "@/types/api";

const PAGE_SIZE = 50;

/** The items of the count, to look one up without a barcode and to see what is still open. */
export function CountLines({
  count,
  onCount,
}: {
  count: StockCountDetail;
  /** Left out for people who cannot count. */
  onCount?: (itemId: string) => void;
}) {
  const [filter, setFilter] = useState("open");
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(typed.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [typed]);

  const query = useQuery({
    queryKey: ["stock-counts", count.id, "lines", filter, search, page],
    queryFn: () => {
      const params = new URLSearchParams({
        filter,
        page: String(page),
        page_size: String(PAGE_SIZE),
      });
      if (search) params.set("search", search);
      return countGet<PaginatedResponse<CountLine>>(count, `/lines?${params.toString()}`);
    },
    placeholderData: keepPreviousData,
  });
  const rows = query.data?.items ?? [];

  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-3">
        <Select
          aria-label="Show"
          className="h-11"
          value={filter}
          onChange={(e) => {
            setFilter(e.target.value);
            setPage(1);
          }}
        >
          <option value="open">Not counted yet</option>
          <option value="counted">Counted</option>
          <option value="recount">Count again</option>
          <option value="all">All items</option>
        </Select>
        <Input
          className="h-11 sm:col-span-2"
          maxLength={160}
          placeholder="Search code or name..."
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
      </div>
      {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
      <Card>
        <CardContent className="divide-y p-0">
          {rows.length === 0 && (
            <p className="py-8 text-center text-sm text-muted-foreground">
              {query.isLoading ? "Loading..." : "No items to show."}
            </p>
          )}
          {rows.map((r) => (
            <div key={r.item_id} className="flex flex-wrap items-center gap-3 px-4 py-2">
              <div className="min-w-48 flex-1">
                <div className="font-medium">
                  {r.name}
                  {r.name_bn && <span className="ml-2 font-normal">{r.name_bn}</span>}
                </div>
                <div className="font-mono text-xs text-muted-foreground">
                  {r.sku}
                  {r.category_name && <span className="font-sans"> · {r.category_name}</span>}
                </div>
              </div>
              <div className="flex flex-wrap gap-1">
                {r.needs_recount && <Badge variant="destructive">Count again</Badge>}
                {r.is_found && <Badge variant="warning">Found here</Badge>}
                {r.left_out && <Badge variant="secondary">Left out</Badge>}
                {r.on_hand !== undefined && (
                  <Badge variant="outline">System: {formatNumber(r.on_hand)}</Badge>
                )}
              </div>
              <div className="w-28 text-right font-mono text-sm">
                {r.counted_qty === null
                  ? "—"
                  : `${formatNumber(r.counted_qty)} ${r.unit_of_measure}`}
              </div>
              {onCount && (
                <Button className="h-11" variant="outline" onClick={() => onCount(r.item_id)}>
                  Count
                </Button>
              )}
            </div>
          ))}
        </CardContent>
      </Card>
      <Pager page={page} pageSize={PAGE_SIZE} total={query.data?.total ?? 0} onPage={setPage} />
    </div>
  );
}
