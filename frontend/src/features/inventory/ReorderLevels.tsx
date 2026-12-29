import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, Upload } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { CsvImport, DownloadButton } from "@/components/common/CsvImport";
import { formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { resolveWriteBranch } from "@/lib/branch";
import { cn } from "@/lib/utils";
import type { PaginatedResponse, ReorderImportResult, ReorderSetting } from "@/types/api";

type Field = "reorder_level" | "reorder_qty" | "max_level";
type Draft = Record<Field, string>;

const FIELDS: { field: Field; label: string }[] = [
  { field: "reorder_level", label: "Reorder at" },
  { field: "reorder_qty", label: "Order quantity" },
  { field: "max_level", label: "Maximum" },
];

const trimmed = (value: string | null) => (value === null ? "" : formatNumber(value));

function savedValues(row: ReorderSetting): Draft {
  return {
    reorder_level: trimmed(row.reorder_level),
    reorder_qty: trimmed(row.reorder_qty),
    max_level: trimmed(row.max_level),
  };
}

function isBad(field: Field, value: string, wholeOnly: boolean): boolean {
  const text = value.trim();
  if (!text) return false;
  if (!/^\d{1,10}(\.\d{1,4})?$/.test(text)) return true;
  if (field !== "reorder_level" && Number(text) === 0) return true;
  return wholeOnly && !Number.isInteger(Number(text));
}

/** Typed values per item, kept until they are saved (also over pages, and after an error). */
function useLevelDrafts() {
  const queryClient = useQueryClient();
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [bad, setBad] = useState<Record<string, boolean>>({});
  const count = Object.keys(drafts).length;

  const reset = () => {
    setDrafts({});
    setBad({});
  };

  const edit = (row: ReorderSetting, field: Field, value: string) => {
    const saved = savedValues(row);
    const next = { ...(drafts[row.item_id] ?? saved), [field]: value };
    const same = FIELDS.every(({ field: f }) => next[f].trim() === saved[f]);
    setDrafts((all) => {
      const rest = { ...all };
      delete rest[row.item_id];
      return same ? rest : { ...rest, [row.item_id]: next };
    });
    setBad((all) => ({
      ...all,
      [row.item_id]:
        !same && FIELDS.some(({ field: f }) => isBad(f, next[f], row.whole_units_only)),
    }));
  };

  const saveMut = useMutation<{ changed: number }, ApiError>({
    mutationFn: () =>
      apiRequest("/inventory/reorder-settings", {
        method: "PUT",
        body: JSON.stringify({
          rows: Object.entries(drafts).map(([item_id, d]) => ({
            item_id,
            reorder_level: d.reorder_level.trim() || null,
            reorder_qty: d.reorder_qty.trim() || null,
            max_level: d.max_level.trim() || null,
          })),
        }),
      }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["items"] }),
        queryClient.invalidateQueries({ queryKey: ["item"] }),
        queryClient.invalidateQueries({ queryKey: ["audit-logs"] }),
      ]);
      reset();
    },
  });

  return { drafts, edit, reset, count, hasBad: Object.values(bad).some(Boolean), saveMut };
}

type LevelDrafts = ReturnType<typeof useLevelDrafts>;

function SaveBar({ levels }: { levels: LevelDrafts }) {
  const { count, hasBad, saveMut, reset } = levels;
  if (count === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" disabled={hasBad || saveMut.isPending} onClick={() => saveMut.mutate()}>
        {saveMut.isPending ? "Saving..." : `Save ${count} ${count === 1 ? "change" : "changes"}`}
      </Button>
      <Button size="sm" variant="outline" disabled={saveMut.isPending} onClick={reset}>
        Undo
      </Button>
      {hasBad && (
        <span className="text-xs text-destructive">
          Use numbers above zero (whole numbers for items sold in whole units).
        </span>
      )}
    </div>
  );
}

function LevelCells({
  row,
  editable,
  levels,
}: {
  row: ReorderSetting;
  editable: boolean;
  levels: LevelDrafts;
}) {
  const values = levels.drafts[row.item_id] ?? savedValues(row);
  return (
    <>
      {FIELDS.map(({ field, label }) => (
        <TableCell key={field} className="text-right font-mono text-xs">
          {editable ? (
            <Input
              className="ml-auto h-8 w-24 text-right font-mono text-xs"
              inputMode="decimal"
              aria-label={`${label} of ${row.sku} in ${row.branch_code}`}
              aria-invalid={isBad(field, values[field], row.whole_units_only)}
              placeholder={
                field === "reorder_level" ? `${formatNumber(row.default_level)} (default)` : "—"
              }
              disabled={levels.saveMut.isPending}
              value={values[field]}
              onChange={(e) => levels.edit(row, field, e.target.value)}
            />
          ) : field === "reorder_level" && row.reorder_level === null ? (
            <span className="text-muted-foreground">
              {row.is_carried ? `${formatNumber(row.default_level)} (default)` : "Not stocked here"}
            </span>
          ) : (
            trimmed(row[field]) || "—"
          )}
        </TableCell>
      ))}
    </>
  );
}

function AvailableCell({ row }: { row: ReorderSetting }) {
  const available = Number(row.available);
  return (
    <TableCell
      className={cn("text-right font-mono text-xs", available < 0 && "text-destructive")}
    >
      {formatNumber(row.available)} {row.unit_of_measure}
      {Number(row.effective_level) > 0 && available <= Number(row.effective_level) && (
        <Badge variant="warning" className="ml-1 px-1.5 py-0 text-[10px]">
          Low
        </Badge>
      )}
    </TableCell>
  );
}

const HELP =
  "Reorder at: leave empty for the company default, 0 for no alert. The order quantity and the maximum are optional.";

/** Typed levels belong to one branch: switching the branch starts again, so that they can never
 *  be saved in another one. */
function useBranchKey(): string | null {
  return resolveWriteBranch(useAuth().defaultBranchId);
}

/** One item: its levels in every branch the user sees. Only the active branch can be edited. */
export function ItemReorderCard({ itemId }: { itemId: string }) {
  const branchId = useBranchKey();
  return <ItemLevels key={`${itemId}:${branchId}`} itemId={itemId} writeBranchId={branchId} />;
}

function ItemLevels({ itemId, writeBranchId }: { itemId: string; writeBranchId: string | null }) {
  const { hasPermission } = useAuth();
  const levels = useLevelDrafts();
  const canWrite = hasPermission("items:write");
  const query = useQuery({
    queryKey: ["items", "reorder-settings", { itemId }],
    queryFn: () =>
      apiRequest<PaginatedResponse<ReorderSetting>>(
        `/inventory/reorder-settings?item_id=${itemId}&page=1&page_size=200`
      ),
  });
  const rows = query.data?.items ?? [];

  return (
    <Card>
      <CardHeader className="space-y-1.5">
        <CardTitle>Reorder by Branch</CardTitle>
        <p className="text-xs text-muted-foreground">
          {HELP}
          {canWrite &&
            (writeBranchId
              ? " You can change the branch selected at the top."
              : " Select one branch at the top to change its levels.")}
        </p>
        {levels.saveMut.isError && (
          <Alert variant="destructive">{levels.saveMut.error.message}</Alert>
        )}
        <SaveBar levels={levels} />
      </CardHeader>
      <CardContent className="p-0">
        {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Branch</TableHead>
              <TableHead className="text-right">Available</TableHead>
              {FIELDS.map((f) => (
                <TableHead key={f.field} className="text-right">
                  {f.label}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.isLoading && (
              <TableRow>
                <TableCell colSpan={5} className="py-6 text-center text-muted-foreground">
                  Loading...
                </TableCell>
              </TableRow>
            )}
            {rows.map((row) => (
              <TableRow key={row.branch_id}>
                <TableCell>
                  <span className="font-mono font-medium">{row.branch_code}</span> —{" "}
                  {row.branch_name}
                </TableCell>
                <AvailableCell row={row} />
                <LevelCells
                  row={row}
                  editable={canWrite && row.branch_id === writeBranchId}
                  levels={levels}
                />
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

const PAGE_SIZE = 50;

/** Export and import of the levels: of the active branch, or of all branches together. */
function LevelFiles({ unsaved = false }: { unsaved?: boolean }) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  return (
    <div className="flex flex-wrap items-center gap-2">
      {hasPermission("items:read") && (
        <DownloadButton path="/inventory/reorder-settings/export" fileName="reorder-levels.csv">
          Export
        </DownloadButton>
      )}
      {hasPermission("items:write") && (
        <Button
          variant="outline"
          size="sm"
          disabled={unsaved}
          title={unsaved ? "Save or undo your changes first" : undefined}
          onClick={() => setOpen(true)}
        >
          <Upload className="h-3.5 w-3.5" />
          Import
        </Button>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[85vh] max-w-3xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Import reorder levels</DialogTitle>
            <DialogDescription>
              Export the list, change the numbers and choose the file here. A row without any number
              stays as it is. A row with a number replaces all three levels. All rows are saved, or
              none.
            </DialogDescription>
          </DialogHeader>
          <CsvImport<ReorderImportResult>
            path="/inventory/reorder-settings/import"
            onImported={() => {
              void queryClient.invalidateQueries({ queryKey: ["items"] });
              void queryClient.invalidateQueries({ queryKey: ["item"] });
              void queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
            }}
            renderResult={(result) =>
              `Saved. ${result.changed} of ${result.rows} rows had new levels.`
            }
          />
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** Every stock item in the active branch, saved together. */
export function ReorderLevelsGrid() {
  const branchId = useBranchKey();
  if (!branchId) {
    return (
      <div className="space-y-3">
        <Alert>
          Select one branch at the top to see and change its reorder levels. With a file you can
          change the levels of all branches together.
        </Alert>
        <LevelFiles />
      </div>
    );
  }
  return <BranchLevels key={branchId} branchId={branchId} />;
}

function BranchLevels({ branchId }: { branchId: string }) {
  const { hasPermission } = useAuth();
  const levels = useLevelDrafts();
  const [search, setSearch] = useState("");
  const [onlyOwn, setOnlyOwn] = useState(false);
  const [page, setPage] = useState(1);
  const canWrite = hasPermission("items:write");

  const query = useQuery({
    queryKey: ["items", "reorder-settings", { branchId, search, onlyOwn, page }],
    queryFn: () => {
      const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
      if (search.trim()) params.set("search", search.trim());
      if (onlyOwn) params.set("only_own", "true");
      return apiRequest<PaginatedResponse<ReorderSetting>>(
        `/inventory/reorder-settings?${params.toString()}`
      );
    },
    placeholderData: (prev) => prev,
  });

  const rows = query.data?.items ?? [];
  const pages = Math.max(1, Math.ceil((query.data?.total ?? 0) / PAGE_SIZE));

  return (
    <Card>
      <CardHeader className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Reorder Levels{rows[0] ? ` — ${rows[0].branch_name}` : ""}</CardTitle>
          <LevelFiles unsaved={levels.count > 0} />
        </div>
        <p className="text-xs text-muted-foreground">{HELP}</p>
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative w-full max-w-sm">
            <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              className="pl-9"
              aria-label="Search items"
              placeholder="Search SKU, name or supplier..."
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setPage(1);
              }}
            />
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={onlyOwn}
              onChange={(e) => {
                setOnlyOwn(e.target.checked);
                setPage(1);
              }}
            />
            Only items with their own levels
          </label>
          <SaveBar levels={levels} />
        </div>
        {levels.saveMut.isError && (
          <Alert variant="destructive">{levels.saveMut.error.message}</Alert>
        )}
        {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
      </CardHeader>
      <CardContent className="p-0">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Item</TableHead>
              <TableHead className="text-right">Available</TableHead>
              {FIELDS.map((f) => (
                <TableHead key={f.field} className="text-right">
                  {f.label}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={5} className="py-8 text-center text-muted-foreground">
                  {query.isLoading ? "Loading..." : "No items found."}
                </TableCell>
              </TableRow>
            )}
            {rows.map((row) => (
              <TableRow key={row.item_id}>
                <TableCell>
                  <Link to={`/inventory/${row.item_id}`} className="font-medium hover:underline">
                    {row.name}
                  </Link>
                  <div className="font-mono text-xs text-muted-foreground">{row.sku}</div>
                </TableCell>
                <AvailableCell row={row} />
                <LevelCells row={row} editable={canWrite} levels={levels} />
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <div className="flex items-center justify-between p-3 text-xs text-muted-foreground">
          <span>
            Page {page} of {pages} ({query.data?.total ?? 0} items)
          </span>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={page <= 1}
              onClick={() => setPage((p) => p - 1)}
            >
              Previous
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={page >= pages}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
