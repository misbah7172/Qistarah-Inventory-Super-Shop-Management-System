import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useRef, useState } from "react";

import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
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
import { ApiError, apiRequest } from "@/lib/api";
import { useCanSeeCosts } from "@/lib/costs";
import { type CsvFile, CsvFileError, readCsvFile } from "@/lib/csvFile";
import { useCurrency } from "@/lib/currency";
import type {
  PriceHistoryRow,
  PriceImportResult,
  PriceItem,
  PriceConflictList,
  PriceTier,
} from "@/types/api";

/** Branch prices below the head-office minimum, after a save or an unlock. */
export function PriceConflicts({ result }: { result: PriceConflictList }) {
  const { symbol } = useCurrency();
  const count = result.conflicts.length + result.other_conflicts;
  if (count === 0) return null;
  return (
    <div className="mt-2 text-sm">
      <p className="font-medium">
        {count} branch {count === 1 ? "price is" : "prices are"} below the head-office
        minimum. Change{" "}
        {count === 1 ? "it" : "them"}, or sales there will be refused:
      </p>
      <ul className="mt-1 max-h-40 list-disc overflow-y-auto pl-5">
        {result.conflicts.map((c) => (
          <li key={`${c.branch_code}|${c.sku}|${c.unit_code}|${c.tier_code}`}>
            {c.branch_code}: {c.sku} per {c.unit_code} ({c.tier_code}){" "}
            {formatCurrency(c.price, symbol)}
            {c.central_min_price && `, minimum ${formatCurrency(c.central_min_price, symbol)}`}
          </li>
        ))}
        {result.other_conflicts > 0 && <li>{result.other_conflicts} in other branches</li>}
      </ul>
    </div>
  );
}

export function PriceHistoryDialog({
  item,
  onClose,
}: {
  item: PriceItem | null;
  onClose: () => void;
}) {
  const { symbol } = useCurrency();
  const canSeeCosts = useCanSeeCosts();
  const query = useQuery({
    queryKey: ["prices", "history", item?.item_id],
    queryFn: () => apiRequest<PriceHistoryRow[]>(`/prices/history?item_id=${item?.item_id}`),
    enabled: item !== null,
  });
  return (
    <Dialog open={item !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[85vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Price history: {item?.name}</DialogTitle>
          <DialogDescription>Newest first. Prices include VAT.</DialogDescription>
        </DialogHeader>
        {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
        <Table sortable>
          <TableHeader>
            <TableRow>
              <TableHead>From</TableHead>
              <TableHead>Prices of</TableHead>
              <TableHead>Price group</TableHead>
              <TableHead>Unit</TableHead>
              <TableHead className="text-right">Price</TableHead>
              {canSeeCosts && <TableHead className="text-right">Minimum</TableHead>}
              <TableHead>By</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {(query.data ?? []).map((row) => (
              <TableRow key={row.id}>
                <TableCell data-sort={row.effective_from} className="whitespace-nowrap">
                  {row.effective_from > "2000-01-01" ? row.effective_from : "Start"}
                </TableCell>
                <TableCell>{row.branch_code ?? "Head office"}</TableCell>
                <TableCell>{row.tier_name}</TableCell>
                <TableCell>
                  {row.unit_code}
                  {row.unit_factor && (
                    <span className="text-xs text-muted-foreground">
                      {" "}
                      ({formatNumber(row.unit_factor)} {item?.unit_of_measure})
                    </span>
                  )}
                </TableCell>
                <TableCell className="text-right font-mono">
                  {row.price === null ? "Ended" : formatCurrency(row.price, symbol)}
                </TableCell>
                {canSeeCosts && (
                  <TableCell className="text-right font-mono">
                    {formatCurrency(row.min_price, symbol)}
                  </TableCell>
                )}
                <TableCell>{row.created_by_username ?? "System"}</TableCell>
              </TableRow>
            ))}
            {query.data?.length === 0 && (
              <TableRow>
                <TableCell
                  colSpan={canSeeCosts ? 7 : 6}
                  className="py-6 text-center text-muted-foreground"
                >
                  No prices yet.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </DialogContent>
    </Dialog>
  );
}

const MAX_CHARACTERS = 2_000_000;

export function PriceImportDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const [file, setFile] = useState<CsvFile | null>(null);
  const [fileError, setFileError] = useState("");
  const importKey = useRef(crypto.randomUUID());
  const picks = useRef(0);

  const checkMut = useMutation<PriceImportResult, ApiError, CsvFile>({
    mutationFn: ({ name, content }) =>
      apiRequest<PriceImportResult>("/prices/import/validate", {
        method: "POST",
        body: JSON.stringify({ csv_content: content, file_name: name }),
      }),
  });
  const importMut = useMutation<PriceImportResult, ApiError>({
    mutationFn: () =>
      apiRequest<PriceImportResult>("/prices/import", {
        method: "POST",
        headers: { "Idempotency-Key": importKey.current },
        body: JSON.stringify({ csv_content: file?.content, file_name: file?.name }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["prices"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
    },
  });

  const reset = () => {
    picks.current += 1;
    importKey.current = crypto.randomUUID();
    setFile(null);
    setFileError("");
    checkMut.reset();
    importMut.reset();
  };

  const pick = async (chosen: File | undefined) => {
    reset();
    if (!chosen) return;
    const pickNumber = picks.current;
    try {
      const next = await readCsvFile(chosen, MAX_CHARACTERS);
      if (pickNumber !== picks.current) return; // another file was chosen meanwhile
      setFile(next);
      checkMut.mutate(next);
    } catch (error) {
      if (pickNumber !== picks.current) return;
      setFileError(error instanceof CsvFileError ? error.message : "The file cannot be read.");
    }
  };

  const checked = checkMut.data;
  const done = importMut.data;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) return;
        reset();
        onClose();
      }}
    >
      <DialogContent className="max-h-[85vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Import prices</DialogTitle>
          <DialogDescription>
            Export the list, change the prices and choose the file here. An empty branch means
            head office, an empty date means today. All rows are saved, or none.
          </DialogDescription>
        </DialogHeader>
        {!done && (
          <Input
            type="file"
            accept=".csv,text/csv"
            aria-label="CSV file"
            disabled={importMut.isPending}
            onClick={(e) => {
              // Without this the browser ignores choosing the same, corrected file again.
              e.currentTarget.value = "";
              reset();
            }}
            onChange={(e) => pick(e.target.files?.[0])}
          />
        )}
        {fileError && <Alert variant="destructive">{fileError}</Alert>}
        {checkMut.isPending && <p className="text-sm text-muted-foreground">Checking...</p>}
        {checkMut.isError && <Alert variant="destructive">{checkMut.error.message}</Alert>}
        {importMut.isError && <Alert variant="destructive">{importMut.error.message}</Alert>}
        {done && (
          <Alert>
            <p>{done.changed} prices saved.</p>
            <PriceConflicts result={done} />
          </Alert>
        )}
        {checked && !done && checked.errors.length > 0 && (
          <div className="space-y-2">
            <Alert variant="destructive">
              {checked.errors.length} {checked.errors.length === 1 ? "error" : "errors"}. Fix the
              file and choose it again. Nothing was saved.
            </Alert>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-16">Row</TableHead>
                  <TableHead>SKU</TableHead>
                  <TableHead>Problem</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {checked.errors.slice(0, 200).map((e, index) => (
                  <TableRow key={`${e.row}|${index}`}>
                    <TableCell>{e.row}</TableCell>
                    <TableCell className="font-mono text-xs">{e.sku}</TableCell>
                    <TableCell>{e.message}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
        {checked && !done && checked.errors.length === 0 && (
          <div className="space-y-2">
            <p className="text-sm">
              {checked.rows} rows: {checked.changed} to change, {checked.unchanged} the same.
            </p>
            <PriceConflicts result={checked} />
            {checked.changes.length > 0 && (
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>SKU</TableHead>
                    <TableHead>Prices of</TableHead>
                    <TableHead>From</TableHead>
                    <TableHead className="text-right">Old price</TableHead>
                    <TableHead className="text-right">New price</TableHead>
                    <TableHead className="text-right">New minimum</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {checked.changes.map((c) => (
                    <TableRow key={c.row}>
                      <TableCell>
                        <span className="font-mono text-xs">{c.sku}</span> per {c.unit_code}
                        {c.unit_factor && ` (${formatNumber(c.unit_factor)} ${c.base_unit})`}
                      </TableCell>
                      <TableCell>
                        {c.branch_code ?? "Head office"}, {c.tier_code}
                      </TableCell>
                      <TableCell>{c.effective_from}</TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(c.old_price, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(c.price, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(c.min_price, symbol)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
            {checked.changed > checked.changes.length && (
              <p className="text-xs text-muted-foreground">
                The first {checked.changes.length} changes are shown.
              </p>
            )}
          </div>
        )}
        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => {
              reset();
              onClose();
            }}
          >
            {done ? "Close" : "Cancel"}
          </Button>
          {!done && (
            <Button
              disabled={
                !checked || checked.errors.length > 0 || checked.changed === 0 || importMut.isPending
              }
              onClick={() => importMut.mutate()}
            >
              {importMut.isPending ? "Importing..." : "Import"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Rename, add and switch off price groups (`prices:manage`). */
export function PriceGroupsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [names, setNames] = useState<Record<string, string>>({});
  const [newName, setNewName] = useState("");
  const [newCode, setNewCode] = useState("");
  const query = useQuery({
    queryKey: ["prices", "tiers", "all"],
    queryFn: () => apiRequest<PriceTier[]>("/price-tiers?include_inactive=true"),
    enabled: open,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["prices"] });
  const updateMut = useMutation<
    PriceTier,
    ApiError,
    { id: string; body: { name?: string; is_active?: boolean } }
  >({
    mutationFn: ({ id, body }) =>
      apiRequest<PriceTier>(`/price-tiers/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
    onSuccess: (tier) => {
      setNames((old) => ({ ...old, [tier.id]: tier.name }));
      refresh();
    },
  });
  const createMut = useMutation<PriceTier, ApiError>({
    mutationFn: () =>
      apiRequest<PriceTier>("/price-tiers", {
        method: "POST",
        body: JSON.stringify({ name: newName.trim(), code: newCode.trim() }),
      }),
    onSuccess: () => {
      setNewName("");
      setNewCode("");
      refresh();
    },
  });
  const error = updateMut.error ?? createMut.error ?? query.error;
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Price groups</DialogTitle>
          <DialogDescription>
            Customers without a group pay retail. An item without a price in a group uses its
            retail price.
          </DialogDescription>
        </DialogHeader>
        {error && <Alert variant="destructive">{error.message}</Alert>}
        <div className="space-y-2">
          {(query.data ?? []).map((tier) => {
            const name = names[tier.id] ?? tier.name;
            return (
              <div key={tier.id} className="flex items-center gap-2">
                <Input
                  aria-label={`Name of ${tier.code}`}
                  maxLength={64}
                  value={name}
                  onChange={(e) => setNames({ ...names, [tier.id]: e.target.value })}
                />
                {!tier.is_active && <Badge variant="secondary">Off</Badge>}
                {name.trim() !== tier.name && (
                  <Button
                    size="sm"
                    disabled={!name.trim() || updateMut.isPending}
                    onClick={() => updateMut.mutate({ id: tier.id, body: { name: name.trim() } })}
                  >
                    Save
                  </Button>
                )}
                {tier.code !== "retail" && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={updateMut.isPending}
                    onClick={() =>
                      updateMut.mutate({ id: tier.id, body: { is_active: !tier.is_active } })
                    }
                  >
                    {tier.is_active ? "Switch off" : "Switch on"}
                  </Button>
                )}
              </div>
            );
          })}
        </div>
        <div className="grid grid-cols-[1fr_8rem_auto] items-end gap-2 border-t pt-3">
          <div className="space-y-1">
            <Label htmlFor="new-tier-name">New group</Label>
            <Input
              id="new-tier-name"
              maxLength={64}
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="new-tier-code">CSV code</Label>
            <Input
              id="new-tier-code"
              maxLength={32}
              placeholder="hotel"
              value={newCode}
              onChange={(e) => setNewCode(e.target.value)}
            />
          </div>
          <Button
            disabled={!newName.trim() || !newCode.trim() || createMut.isPending}
            onClick={() => createMut.mutate()}
          >
            <Plus className="h-4 w-4" />
            Add
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
