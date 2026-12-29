import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { batchBody, countGet, countPost, newKey } from "@/features/stock-counts/countApi";
import type { CountProblem, StockCountDetail } from "@/types/api";

/** The server takes at most this many items in one request. */
const ITEMS_PER_REQUEST = 100;

/** Problems that another count of the item solves. */
const COUNT_AGAIN = new Set([
  "moved_while_counted",
  "corrected_after_count",
  "tracking_changed",
  "sold_more",
  "older_stock",
  "batch_differs",
]);

/** What must be solved before the count can be sent for approval. */
export function CountProblems({
  count,
  onCountAgain,
  onSaved,
}: {
  count: StockCountDetail;
  /** Left out for people who cannot count. */
  onCountAgain?: (itemId: string) => void;
  onSaved: () => void;
}) {
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const query = useQuery({
    queryKey: ["stock-counts", count.id, "problems"],
    queryFn: () => countGet<CountProblem[]>(count, "/problems"),
  });
  const problems = query.data ?? [];
  const openBatches = problems.filter((p) => p.code === "batches_open");
  const selected = openBatches.filter((p) => chosen.has(p.item_id));

  const noneFound = useMutation({
    mutationFn: async (rows: CountProblem[]) => {
      for (let i = 0; i < rows.length; i += ITEMS_PER_REQUEST) {
        await countPost(
          count,
          "/entries",
          {
            source: "live",
            items: rows.slice(i, i + ITEMS_PER_REQUEST).map((p) => ({
              item_id: p.item_id,
              mode: "add",
              age_seconds: 0,
              parts: p.batches.map((b) => ({ quantity: "0", batch: batchBody(b, true) })),
            })),
          },
          newKey()
        );
      }
    },
    onSuccess: () => setChosen(new Set()),
    // Also after an error: some of the items may be saved.
    onSettled: () => {
      onSaved();
      void query.refetch();
    },
  });

  if (query.isLoading) return <p className="text-sm text-muted-foreground">Checking...</p>;
  if (query.isError) return <Alert variant="destructive">{query.error.message}</Alert>;
  if (problems.length === 0) {
    return (
      <Alert role="status" variant="success">
        No problems. The counted items can be sent for approval.
      </Alert>
    );
  }
  const allChosen = openBatches.length > 0 && selected.length === openBatches.length;
  return (
    <div className="space-y-3">
      {noneFound.isError && <Alert variant="destructive">{noneFound.error.message}</Alert>}
      {onCountAgain && openBatches.length > 0 && (
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="h-5 w-5"
              checked={allChosen}
              onChange={() =>
                setChosen(allChosen ? new Set() : new Set(openBatches.map((p) => p.item_id)))
              }
            />
            Choose all with open batches ({openBatches.length})
          </label>
          <Button
            className="h-11"
            disabled={selected.length === 0 || noneFound.isPending}
            onClick={() => noneFound.mutate(selected)}
          >
            None found: enter 0 ({selected.length})
          </Button>
        </div>
      )}
      <Card>
        <CardContent className="divide-y p-0">
          {problems.map((p) => (
            <div
              key={`${p.item_id}/${p.code}`}
              className="flex flex-wrap items-center gap-3 px-4 py-3"
            >
              {onCountAgain && p.code === "batches_open" && (
                <input
                  type="checkbox"
                  className="h-5 w-5"
                  aria-label={`Choose ${p.sku}`}
                  checked={chosen.has(p.item_id)}
                  onChange={() =>
                    setChosen((old) => {
                      const next = new Set(old);
                      if (!next.delete(p.item_id)) next.add(p.item_id);
                      return next;
                    })
                  }
                />
              )}
              <div className="min-w-48 flex-1">
                <div className="font-medium">
                  {p.name} <span className="font-mono text-xs text-muted-foreground">{p.sku}</span>
                </div>
                <div className="text-sm">{p.message}</div>
              </div>
              {onCountAgain && COUNT_AGAIN.has(p.code) && (
                <Button className="h-11" variant="outline" onClick={() => onCountAgain(p.item_id)}>
                  Count again
                </Button>
              )}
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
