import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useBlocker, useParams } from "react-router-dom";

import { formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/features/auth/useAuth";
import {
  APPROVE_COUNT_PERMISSION,
  connected,
  COUNT_PERMISSION,
  countPost,
  newKey,
  shopTime,
  STATUS_LABELS,
  STATUS_VARIANTS,
} from "@/features/stock-counts/countApi";
import type { CountMode } from "@/features/stock-counts/countDraft";
import { CountLines } from "@/features/stock-counts/CountLines";
import { CountPanel, type CountPanelHandle } from "@/features/stock-counts/CountPanel";
import { CountProblems } from "@/features/stock-counts/CountProblems";
import { CountReviewPanel } from "@/features/stock-counts/CountReviewPanel";
import { CountSheetDialog } from "@/features/stock-counts/CountSheetDialog";
import { PaperEntry } from "@/features/stock-counts/PaperEntry";
import { ReasonDialog } from "@/features/stock-counts/ReasonDialog";
import { apiRequest } from "@/lib/api";
import { BRANCH_HEADER } from "@/lib/branch";
import type { StockCountDetail } from "@/types/api";

export function StockCountPage() {
  const { countId = "" } = useParams();
  // Another count is another page: nothing typed for the first one may reach it.
  return <OneCount key={countId} countId={countId} />;
}

function OneCount({ countId }: { countId: string }) {
  const { user, hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canCount = hasPermission(COUNT_PERMISSION);
  const canApprove = hasPermission(APPROVE_COUNT_PERMISSION);

  const [tab, setTab] = useState("count");
  const [dialog, setDialog] = useState<"submit" | "cancel" | "sheet" | null>(null);
  const [liveDirty, setLiveDirty] = useState(false);
  const [paperDirty, setPaperDirty] = useState(false);
  const panel = useRef<CountPanelHandle>(null);
  // Kept while the branch is switched, so that typed quantities do not disappear.
  const [kept, setKept] = useState<StockCountDetail | null>(null);

  const query = useQuery({
    queryKey: ["stock-counts", countId, "detail"],
    queryFn: () =>
      connected(
        apiRequest<StockCountDetail>(`/stock-counts/${countId}`, {
          headers: kept ? { [BRANCH_HEADER]: kept.branch_id } : undefined,
        })
      ),
    // Others count at the same time.
    refetchInterval: (q) => (q.state.data?.status === "counting" ? 30_000 : false),
  });
  useEffect(() => {
    if (query.data) setKept(query.data);
  }, [query.data]);
  const count = query.data ?? kept;

  const refresh = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["stock-counts"] });
  }, [queryClient]);

  const submitKey = useRef(newKey());
  const submit = useMutation({
    mutationFn: (c: StockCountDetail) =>
      countPost<StockCountDetail>(c, "/submit", undefined, submitKey.current),
    onSuccess: () => setDialog(null),
    onSettled: () => {
      submitKey.current = newKey();
      refresh();
    },
  });
  const cancel = useMutation({
    mutationFn: ({ c, reason }: { c: StockCountDetail; reason: string }) =>
      countPost<StockCountDetail>(c, "/cancel", { reason }),
    onSuccess: () => {
      setDialog(null);
      refresh();
    },
  });

  const dirty = liveDirty || paperDirty;
  const blocker = useBlocker(dirty);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  if (!count) {
    return query.isError ? (
      <Alert variant="destructive">{query.error.message}</Alert>
    ) : (
      <p className="text-sm text-muted-foreground">Loading...</p>
    );
  }

  const { progress } = count;
  const isCounting = count.status === "counting";
  const canCancel =
    (isCounting && count.created_by === user?.id && canCount) ||
    (canApprove && (isCounting || count.status === "submitted"));
  const openItem = (itemId: string, mode?: CountMode) => {
    setTab("count");
    panel.current?.open(itemId, mode);
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Link to="/stock-counts" className="text-sm text-muted-foreground hover:underline">
            Stock Take
          </Link>
          <h1 className="flex flex-wrap items-center gap-2 text-xl font-semibold tracking-tight">
            {count.number}
            <Badge variant={STATUS_VARIANTS[count.status]}>{STATUS_LABELS[count.status]}</Badge>
          </h1>
          <p className="text-sm text-muted-foreground">
            {count.branch_code} / {count.location_name}
            {count.category_names.length > 0 && ` · ${count.category_names.join(", ")}`} · started by{" "}
            {count.created_by_username}, {shopTime(count.created_at)}
          </p>
          {count.notes && <p className="text-sm">{count.notes}</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          {isCounting && (
            <Button variant="outline" className="h-11" onClick={() => setDialog("sheet")}>
              <Printer className="h-4 w-4" />
              Print sheet
            </Button>
          )}
          {canCancel && (
            <Button variant="outline" className="h-11" onClick={() => setDialog("cancel")}>
              Cancel stock take
            </Button>
          )}
          {isCounting && canCount && (
            <Button className="h-11" onClick={() => setDialog("submit")}>
              Send for approval
            </Button>
          )}
        </div>
      </div>

      {isCounting && (
        <div>
          <div className="mb-1 flex flex-wrap justify-between gap-2 text-sm">
            <span>
              {formatNumber(progress.counted)} of {formatNumber(progress.listed)} items counted
            </span>
            {progress.recount > 0 && (
              <span className="font-medium text-destructive">
                {formatNumber(progress.recount)} to count again
              </span>
            )}
          </div>
          <div className="h-2 overflow-hidden rounded bg-muted">
            <div
              className="h-full bg-primary"
              style={{ width: `${(100 * progress.counted) / Math.max(progress.listed, 1)}%` }}
            />
          </div>
        </div>
      )}
      {count.serial_items > 0 && (
        <Alert>
          {formatNumber(count.serial_items)} products with serial numbers are not part of this stock
          take. Correct them in Stock Adjustments.
        </Alert>
      )}
      {count.status === "submitted" && (
        <Alert variant="warning">
          Sent for approval by {count.submitted_by_username}, {shopTime(count.submitted_at)}. The
          stock is not changed yet.
        </Alert>
      )}
      {count.status === "posted" && (
        <Alert variant="success">
          Approved by {count.approved_by_username}, {shopTime(count.approved_at)}.{" "}
          {count.adjustment_code
            ? `The stock was corrected with ${count.adjustment_code}${
                count.adjustment_status === "reversed" ? ", which was reversed later" : ""
              }.`
            : "No quantity had to be corrected."}
          {count.decision_notes && ` Note: ${count.decision_notes}`}
        </Alert>
      )}
      {count.status === "cancelled" && (
        <Alert>
          Cancelled by {count.cancelled_by_username}, {shopTime(count.cancelled_at)}:{" "}
          {count.cancel_reason}. No stock was changed.
        </Alert>
      )}

      {isCounting ? (
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList className="h-12 w-full justify-start overflow-x-auto sm:w-auto">
            {canCount && (
              <>
                <TabsTrigger className="h-10" value="count">
                  Count
                </TabsTrigger>
                <TabsTrigger className="h-10" value="paper">
                  Paper sheet
                </TabsTrigger>
              </>
            )}
            <TabsTrigger className="h-10" value="items">
              Items
            </TabsTrigger>
            <TabsTrigger className="h-10" value="problems">
              Problems
            </TabsTrigger>
          </TabsList>
          {canCount && (
            <>
              {/* Both stay alive behind the other tabs: they hold what is not saved yet. */}
              <TabsContent forceMount value="count" className="data-[state=inactive]:hidden">
                <CountPanel
                  ref={panel}
                  count={count}
                  onSaved={refresh}
                  onDirtyChange={setLiveDirty}
                />
              </TabsContent>
              <TabsContent forceMount value="paper" className="data-[state=inactive]:hidden">
                <PaperEntry count={count} onSaved={refresh} onDirtyChange={setPaperDirty} />
              </TabsContent>
            </>
          )}
          <TabsContent value="items">
            <CountLines count={count} onCount={canCount ? (id) => openItem(id) : undefined} />
          </TabsContent>
          <TabsContent value="problems">
            <CountProblems
              count={count}
              onCountAgain={canCount ? (id) => openItem(id, "replace") : undefined}
              onSaved={refresh}
            />
          </TabsContent>
        </Tabs>
      ) : !canApprove || !count.submitted_at ? (
        <CountLines count={count} />
      ) : (
        <CountReviewPanel count={count} onChanged={refresh} />
      )}

      {dialog === "sheet" && <CountSheetDialog count={count} onClose={() => setDialog(null)} />}
      {dialog === "cancel" && (
        <ReasonDialog
          title={`Cancel ${count.number}`}
          description="What was counted is not used and no stock changes. This cannot be undone."
          action="Cancel stock take"
          destructive
          busy={cancel.isPending}
          error={cancel.isError ? cancel.error.message : null}
          onConfirm={(reason) => cancel.mutate({ c: count, reason })}
          onClose={() => {
            cancel.reset();
            setDialog(null);
          }}
        />
      )}
      {dialog === "submit" && (
        <Dialog open onOpenChange={(open) => !open && setDialog(null)}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Send for approval</DialogTitle>
              <DialogDescription>
                {formatNumber(progress.counted)} items are counted.{" "}
                {progress.not_counted > 0
                  ? `${formatNumber(progress.not_counted)} are not counted; their stock stays as it is.`
                  : "Nothing is left to count."}
              </DialogDescription>
            </DialogHeader>
            {dirty && (
              <Alert variant="destructive">
                You still have quantities that are not saved. Save or remove them first.
              </Alert>
            )}
            {submit.isError && (
              <Alert variant="destructive">
                {submit.error.message}{" "}
                <button
                  type="button"
                  className="underline"
                  onClick={() => {
                    submit.reset();
                    setDialog(null);
                    setTab("problems");
                  }}
                >
                  Show the problems
                </button>
              </Alert>
            )}
            <DialogFooter>
              <Button
                variant="outline"
                className="h-11"
                onClick={() => {
                  submit.reset();
                  setDialog(null);
                }}
              >
                Back
              </Button>
              <Button
                className="h-11"
                disabled={dirty || submit.isPending}
                onClick={() => submit.mutate(count)}
              >
                {submit.isPending ? "Checking..." : "Send for approval"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
      {blocker.state === "blocked" && (
        <Dialog open onOpenChange={(open) => !open && blocker.reset()}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Leave without saving?</DialogTitle>
              <DialogDescription>
                Some counted quantities are not saved yet. They are lost when you leave this page.
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="destructive" className="h-11" onClick={() => blocker.proceed()}>
                Leave
              </Button>
              <Button className="h-11" onClick={() => blocker.reset()}>
                Stay here
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
