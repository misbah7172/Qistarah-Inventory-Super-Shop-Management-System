import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ClipboardList, Plus } from "lucide-react";
import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { BranchBadge } from "@/components/common/BranchBadge";
import { formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import {
  APPROVE_COUNT_PERMISSION,
  connected,
  COUNT_PERMISSION,
  newKey,
  shopTime,
  STATUS_LABELS,
  STATUS_VARIANTS,
} from "@/features/stock-counts/countApi";
import { Pager } from "@/features/stock-counts/Pager";
import { apiRequest } from "@/lib/api";
import { resolveWriteBranch, useOnBranchSwitch } from "@/lib/branch";
import type {
  Category,
  Location,
  PaginatedResponse,
  StockCount,
  StockCountDetail,
  StockCountScope,
} from "@/types/api";

const PAGE_SIZE = 25;

export function StockCountsPage() {
  const { hasPermission, defaultBranchId } = useAuth();
  const canStart = hasPermission(COUNT_PERMISSION) && hasPermission("inventory:read");
  const writeBranch = resolveWriteBranch(defaultBranchId);
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [starting, setStarting] = useState(false);
  useOnBranchSwitch(() => {
    setPage(1);
    setStarting(false);
  });

  const query = useQuery({
    queryKey: ["stock-counts", "list", status, page],
    queryFn: () => {
      const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
      if (status) params.set("status", status);
      return connected(
        apiRequest<PaginatedResponse<StockCount>>(`/stock-counts?${params.toString()}`)
      );
    },
    placeholderData: keepPreviousData,
  });
  const rows = query.data?.items ?? [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <ClipboardList className="h-5 w-5" />
            Stock Take
          </h1>
          <p className="text-sm text-muted-foreground">
            Count the goods at a location. Selling can go on. The stock changes only after a manager
            approves the count.
          </p>
        </div>
        {canStart && (
          <Button
            className="h-11"
            disabled={!writeBranch}
            title={writeBranch ? undefined : "Choose one branch first"}
            onClick={() => setStarting(true)}
          >
            <Plus className="h-4 w-4" />
            Start a stock take
          </Button>
        )}
      </div>

      <Select
        aria-label="Show"
        className="h-11 sm:w-64"
        value={status}
        onChange={(e) => {
          setStatus(e.target.value);
          setPage(1);
        }}
      >
        <option value="">All stock takes</option>
        {Object.entries(STATUS_LABELS).map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </Select>
      {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}

      <Card>
        <CardContent className="divide-y p-0">
          {rows.length === 0 && !query.isError && (
            <p className="py-10 text-center text-sm text-muted-foreground">
              {query.isLoading ? "Loading..." : "No stock takes yet."}
            </p>
          )}
          {rows.map((c) => (
            <Link
              key={c.id}
              to={`/stock-counts/${c.id}`}
              className="flex flex-wrap items-center gap-3 px-4 py-3 hover:bg-accent"
            >
              <div className="min-w-48 flex-1">
                <div className="font-medium">
                  <span className="font-mono">{c.number}</span>
                  <BranchBadge code={c.branch_code} />
                </div>
                <div className="text-sm text-muted-foreground">
                  {c.location_name} · {c.created_by_username}, {shopTime(c.created_at)}
                </div>
              </div>
              <div className="text-sm text-muted-foreground">
                {formatNumber(c.progress.counted)} of {formatNumber(c.progress.listed)} counted
              </div>
              <Badge variant={STATUS_VARIANTS[c.status]}>{STATUS_LABELS[c.status]}</Badge>
            </Link>
          ))}
        </CardContent>
      </Card>
      <Pager page={page} pageSize={PAGE_SIZE} total={query.data?.total ?? 0} onPage={setPage} />

      {starting && writeBranch && (
        <StartDialog branchId={writeBranch} onClose={() => setStarting(false)} />
      )}
    </div>
  );
}

function StartDialog({ branchId, onClose }: { branchId: string; onClose: () => void }) {
  const { hasPermission } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const canSeeItems = hasPermission("items:read");
  const canShowStock = hasPermission(APPROVE_COUNT_PERMISSION);
  const [locationId, setLocationId] = useState("");
  const [scope, setScope] = useState<StockCountScope>("all");
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [blind, setBlind] = useState(true);
  const [notes, setNotes] = useState("");
  const request = useRef({ body: "", key: "" });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });
  const locations = (locationsQuery.data ?? []).filter(
    (l) => l.is_active && l.branch_id === branchId
  );
  const location = locationId || (locations.length === 1 ? locations[0].id : "");
  const categoriesQuery = useQuery({
    queryKey: ["categories"],
    queryFn: () => apiRequest<Category[]>("/categories"),
    enabled: canSeeItems,
  });
  const categories = categoriesQuery.data ?? [];
  const parents = categories.filter((c) => !c.parent_id);

  const start = useMutation({
    mutationFn: () => {
      const body = JSON.stringify({
        location_id: location,
        scope_kind: scope,
        category_ids: scope === "categories" ? [...chosen] : [],
        is_blind: blind,
        notes: notes.trim() || null,
      });
      if (request.current.body !== body) request.current = { body, key: newKey() };
      return connected(
        apiRequest<StockCountDetail>("/stock-counts", {
          method: "POST",
          headers: { "Idempotency-Key": request.current.key },
          body,
        })
      );
    },
    onSuccess: (count) => {
      void queryClient.invalidateQueries({ queryKey: ["stock-counts"] });
      navigate(`/stock-counts/${count.id}`);
    },
  });

  const box = (c: Category, inner: boolean) => (
    <label key={c.id} className={`flex min-h-10 items-center gap-2 text-sm ${inner ? "pl-6" : ""}`}>
      <input
        type="checkbox"
        className="h-5 w-5"
        checked={chosen.has(c.id) || (c.parent_id !== null && chosen.has(c.parent_id))}
        disabled={c.parent_id !== null && chosen.has(c.parent_id)}
        onChange={() =>
          setChosen((old) => {
            const next = new Set(old);
            if (!next.delete(c.id)) next.add(c.id);
            return next;
          })
        }
      />
      {c.name}
    </label>
  );

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Start a stock take</DialogTitle>
          <DialogDescription>
            First enter all goods you received, sold or moved until now. A receipt entered later
            looks like missing or extra stock.
          </DialogDescription>
        </DialogHeader>
        {start.isError && <Alert variant="destructive">{start.error.message}</Alert>}
        {locationsQuery.isError && (
          <Alert variant="destructive">{locationsQuery.error.message}</Alert>
        )}
        <div className="space-y-1">
          <Label htmlFor="count-location">Location</Label>
          <Select
            id="count-location"
            className="h-11"
            value={location}
            onChange={(e) => setLocationId(e.target.value)}
          >
            <option value="">Choose...</option>
            {locations.map((l) => (
              <option key={l.id} value={l.id}>
                {l.code} — {l.name}
              </option>
            ))}
          </Select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="count-scope">What do you count?</Label>
          <Select
            id="count-scope"
            className="h-11"
            value={scope}
            onChange={(e) => setScope(e.target.value as StockCountScope)}
          >
            <option value="all">Everything at this location</option>
            {canSeeItems && <option value="categories">Some categories</option>}
            <option value="chosen">Only what I scan</option>
          </Select>
        </div>
        {scope === "categories" && (
          <div className="max-h-56 overflow-y-auto rounded-md border px-3 py-1">
            {parents.flatMap((p) => [
              box(p, false),
              ...categories.filter((c) => c.parent_id === p.id).map((c) => box(c, true)),
            ])}
          </div>
        )}
        {canShowStock ? (
          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 h-5 w-5"
              checked={blind}
              onChange={(e) => setBlind(e.target.checked)}
            />
            <span>
              Hide the system quantity while counting
              <span className="block text-xs text-muted-foreground">
                Recommended: people then count what is really there.
              </span>
            </span>
          </label>
        ) : (
          <p className="text-sm text-muted-foreground">
            The system quantity is hidden while you count.
          </p>
        )}
        <div className="space-y-1">
          <Label htmlFor="count-notes">Note (optional)</Label>
          <Textarea
            id="count-notes"
            maxLength={1000}
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </div>
        <DialogFooter>
          <Button variant="outline" className="h-11" onClick={onClose}>
            Back
          </Button>
          <Button
            className="h-11"
            disabled={
              !location || start.isPending || (scope === "categories" && chosen.size === 0)
            }
            onClick={() => start.mutate()}
          >
            {start.isPending ? "Starting..." : "Start"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
