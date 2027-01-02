import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileSpreadsheet, ShieldAlert, Undo2 } from "lucide-react";
import { type ReactNode, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { CsvImport, DownloadButton } from "@/components/common/CsvImport";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { newKey } from "@/features/stock-counts/countApi";
import { ApiError, apiRequest } from "@/lib/api";
import { ALL_BRANCHES, BRANCH_HEADER } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import type { OpeningImportBatch } from "@/types/api";

const HISTORY_KEY = ["opening-imports"];

const TYPE_LABELS: Record<OpeningImportBatch["import_type"], string> = {
  products: "Products",
  barcodes: "Packs and barcodes",
  opening_stock: "Opening stock",
  opening_accounts: "Account balances",
};

/** An import can touch nearly every list: products, stock, accounts, reports. */
function useRefreshAll() {
  const queryClient = useQueryClient();
  return () =>
    void queryClient.invalidateQueries({ predicate: (query) => query.queryKey[0] !== "auth" });
}

export function OpeningSetupPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const refreshAll = useRefreshAll();
  const [undoCount, setUndoCount] = useState(0);

  if (!hasPermission("opening:import")) {
    return (
      <div className="space-y-4">
        <h1 className="text-xl font-semibold tracking-tight">Opening Setup</h1>
        <Alert variant="warning" className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 shrink-0" />
          Your role cannot import opening data. Ask your administrator.
        </Alert>
      </div>
    );
  }

  const canSeeCosts = hasPermission("costs:read");
  const canWriteItems = hasPermission("items:write");
  const canImportBarcodes =
    canWriteItems && hasPermission("barcodes:write") && hasPermission("items:read");
  const noCosts =
    "This file has cost prices, and your role cannot see cost prices. Ask your administrator to import it.";
  const saved = (batch: OpeningImportBatch) =>
    `Saved: ${batch.row_count.toLocaleString()} ${batch.row_count === 1 ? "row" : "rows"} (${batch.batch_code}).`;

  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <FileSpreadsheet className="h-5 w-5 text-primary" />
          Opening Setup
        </h1>
        <p className="text-sm text-muted-foreground">
          Bring your products, stock and balances into the system before you start. Work through the
          tabs from left to right. Prices are imported in the{" "}
          <Link to="/prices" className="text-primary underline">
            Price List
          </Link>
          , reorder levels in{" "}
          <Link to="/purchase-orders?tab=levels" className="text-primary underline">
            Reorder Levels
          </Link>
          .
        </p>
      </div>

      <Tabs defaultValue="products">
        <TabsList className="h-auto flex-wrap justify-start">
          <TabsTrigger value="products">1. Products</TabsTrigger>
          <TabsTrigger value="barcodes">2. Packs and barcodes</TabsTrigger>
          <TabsTrigger value="stock">3. Opening stock</TabsTrigger>
          <TabsTrigger value="accounts">4. Account balances</TabsTrigger>
        </TabsList>

        <ImportTab
          value="products"
          title="Products"
          template="products"
          help={
            <>
              One row for each product. Only new products are added; a product that already exists is
              reported as a problem.
              {!hasPermission("categories:write") &&
                " Your role cannot add categories or brands, so use only names that already exist."}
            </>
          }
          refused={
            !canSeeCosts
              ? noCosts
              : canWriteItems
                ? null
                : "Your role cannot add products. Ask your administrator to import this file."
          }
        >
          <CsvImport<OpeningImportBatch>
            path="/setup/import/products"
            onImported={refreshAll}
            renderResult={(batch) => `${saved(batch)} Next: packs and barcodes.`}
          />
        </ImportTab>

        <ImportTab
          value="barcodes"
          title="Packs and barcodes"
          template="barcodes"
          extra={
            hasPermission("items:read") && (
              <DownloadButton path="/setup/export/barcodes" fileName="packs-and-barcodes.csv">
                Export
              </DownloadButton>
            )
          }
          help="Cartons, boxes and other packs of a product, and the barcodes of the piece and of each pack. Export gives you all products with the packs and barcodes they have now."
          refused={
            canImportBarcodes
              ? null
              : "Your role cannot add barcodes and packs. Ask your administrator to import this file."
          }
        >
          <CsvImport<OpeningImportBatch>
            path="/setup/import/barcodes"
            onImported={refreshAll}
            renderResult={(batch) => `${saved(batch)} Next: opening stock.`}
          />
        </ImportTab>

        <ImportTab
          value="stock"
          title="Opening stock"
          template="opening_stock"
          help="How many you have of each product in each warehouse, and what one costs. Import it when the shop is closed: sales wait while it is being saved. If you leave the warehouse empty, the goods go to the main place of the branch selected at the top."
          refused={canSeeCosts ? null : noCosts}
        >
          {/* After an undo it starts again, with a new key. */}
          <CsvImport<OpeningImportBatch>
            key={undoCount}
            path="/setup/import/opening-stock"
            dateLabel="Date of the opening stock"
            onImported={refreshAll}
            renderResult={(batch) =>
              `${saved(batch)} Stock value: ${formatCurrency(batch.total_value, symbol)}. Next: account balances.`
            }
          />
        </ImportTab>

        <ImportTab
          value="accounts"
          title="Account balances"
          template="opening_accounts"
          help="The balance of your other accounts on the first day, for example cash, bank and loans. Leave out the stock value: it was booked with the opening stock."
          refused={null}
        >
          <CsvImport<OpeningImportBatch>
            path="/setup/import/opening-balances"
            subject="Account"
            dateLabel="Date of the balances"
            needsOneBranch
            option={{
              field: "auto_balance_opening_equity",
              label: "If debits and credits differ, book the difference to Opening Balance Equity",
            }}
            onImported={refreshAll}
            renderResult={saved}
          />
        </ImportTab>
      </Tabs>

      <ImportHistory onUndone={() => setUndoCount((n) => n + 1)} />
    </div>
  );
}

/** Stays mounted when another tab is opened, so that a chosen file and a running import are kept. */
function ImportTab({
  value,
  title,
  template,
  extra,
  help,
  refused,
  children,
}: {
  value: string;
  title: string;
  template: string;
  extra?: ReactNode;
  help: ReactNode;
  /** Why this user cannot import the file. */
  refused: string | null;
  children: ReactNode;
}) {
  return (
    <TabsContent value={value} forceMount className="data-[state=inactive]:hidden">
      <Card>
        <CardHeader className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="text-base">{title}</CardTitle>
            <div className="flex flex-wrap items-center gap-2">
              <DownloadButton path={`/setup/templates/${template}`} fileName={`${template}.csv`}>
                Download example file
              </DownloadButton>
              {extra}
            </div>
          </div>
          <p className="max-w-3xl text-sm text-muted-foreground">{help}</p>
        </CardHeader>
        <CardContent>{refused ? <Alert>{refused}</Alert> : children}</CardContent>
      </Card>
    </TabsContent>
  );
}

function ImportHistory({ onUndone }: { onUndone: () => void }) {
  const { hasPermission, canViewAllBranches } = useAuth();
  const { symbol } = useCurrency();
  const [undoing, setUndoing] = useState<OpeningImportBatch | null>(null);
  const canRead = hasPermission("accounting:read");
  const canUndo = hasPermission("costs:read");

  const query = useQuery<OpeningImportBatch[], ApiError>({
    queryKey: HISTORY_KEY,
    queryFn: () => apiRequest<OpeningImportBatch[]>("/setup/imports"),
    enabled: canRead,
  });
  const batches = query.data ?? [];

  return (
    <Card>
      <CardHeader className="space-y-1.5">
        <CardTitle className="text-base">Import history</CardTitle>
        <p className="text-sm text-muted-foreground">
          An opening stock import can be undone here while its goods are untouched. To correct
          account balances, reverse their journal on the Accounting page, with the same date. Correct products and
          barcodes on the page of the product.
        </p>
      </CardHeader>
      <CardContent className="p-0">
        {!canRead && (
          <p className="px-6 pb-6 text-sm">
            Your role cannot see accounting, so the history is not shown.
          </p>
        )}
        {query.isError && (
          <Alert variant="destructive">The history could not be loaded: {query.error.message}</Alert>
        )}
        {canRead && !query.isError && (
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Import</TableHead>
                <TableHead>What</TableHead>
                <TableHead>File</TableHead>
                <TableHead>Date</TableHead>
                <TableHead className="text-right">Rows</TableHead>
                <TableHead className="text-right">Value</TableHead>
                <TableHead>Journal</TableHead>
                <TableHead>By</TableHead>
                <TableHead>Status</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {batches.length === 0 && (
                <TableRow>
                  <TableCell colSpan={9} className="py-6 text-center text-muted-foreground">
                    {query.isLoading ? "Loading..." : "Nothing was imported yet."}
                  </TableCell>
                </TableRow>
              )}
              {batches.map((b) => (
                <TableRow key={b.id}>
                  <TableCell className="whitespace-nowrap font-mono text-xs font-medium">{b.batch_code}</TableCell>
                  <TableCell>{TYPE_LABELS[b.import_type] ?? b.import_type}</TableCell>
                  <TableCell className="max-w-48 break-words text-xs text-muted-foreground">
                    {b.file_name ?? "—"}
                  </TableCell>
                  <TableCell className="whitespace-nowrap text-xs">{b.as_of_date ?? "—"}</TableCell>
                  <TableCell className="text-right">{b.row_count.toLocaleString()}</TableCell>
                  <TableCell className="text-right">
                    {b.import_type === "barcodes" ? "—" : formatCurrency(b.total_value, symbol)}
                  </TableCell>
                  <TableCell className="font-mono text-xs">
                    {b.journal_entry_number ?? "—"}
                  </TableCell>
                  <TableCell className="text-xs">{b.imported_by_username}</TableCell>
                  <TableCell>
                    {b.undone_at ? (
                      <div className="space-y-0.5 text-xs">
                        <Badge variant="secondary">Undone</Badge>
                        <p>
                          {new Date(b.undone_at).toLocaleDateString()} by {b.undone_by_username}
                          {b.undo_journal_entry_number && ` (${b.undo_journal_entry_number})`}
                        </p>
                        <p className="max-w-60 break-words text-muted-foreground">
                          {b.undo_reason}
                        </p>
                      </div>
                    ) : (
                      b.import_type === "opening_stock" &&
                      canUndo &&
                      (b.branch_id || canViewAllBranches) && (
                        <Button
                          variant="outline"
                          size="sm"
                          aria-label={`Undo import ${b.batch_code}`}
                          onClick={() => setUndoing(b)}
                        >
                          <Undo2 className="h-3.5 w-3.5" />
                          Undo
                        </Button>
                      )
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
      {undoing && (
        <UndoDialog
          key={undoing.id}
          batch={undoing}
          onUndone={onUndone}
          onClose={() => setUndoing(null)}
        />
      )}
    </Card>
  );
}

function UndoDialog({
  batch,
  onUndone,
  onClose,
}: {
  batch: OpeningImportBatch;
  onUndone: () => void;
  onClose: () => void;
}) {
  const { symbol } = useCurrency();
  const refreshAll = useRefreshAll();
  const [reason, setReason] = useState("");
  const undoKey = useRef(newKey());
  const ready = reason.trim().length >= 3;

  const undoMut = useMutation<OpeningImportBatch, Error>({
    networkMode: "always",
    mutationFn: () =>
      apiRequest<OpeningImportBatch>(`/setup/imports/${batch.id}/undo`, {
        method: "POST",
        headers: {
          "Idempotency-Key": undoKey.current,
          // The branch of the import, whatever is selected at the top.
          [BRANCH_HEADER]: batch.branch_id ?? ALL_BRANCHES,
        },
        body: JSON.stringify({ reason: reason.trim() }),
      }),
    onSuccess: () => {
      refreshAll();
      onUndone();
      onClose();
    },
  });
  const error = undoMut.error;
  const unknown = error !== null && !(error instanceof ApiError && error.status < 500);

  return (
    <Dialog open onOpenChange={(open) => !open && !undoMut.isPending && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Undo import {batch.batch_code}?</DialogTitle>
          <DialogDescription>
            This takes the goods of this import out of stock again:{" "}
            {batch.row_count.toLocaleString()} rows, {formatCurrency(batch.total_value, symbol)}.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-2 text-sm">
          <ul className="list-disc space-y-1 pl-5">
            <li>The value is taken out of the accounts on the same date, {batch.as_of_date}.</li>
            <li>Serial numbers that came with this import are deleted.</li>
            <li>
              The products and their barcodes stay. A product without other stock gets back the cost
              price that it had before.
            </li>
            <li>
              Batch numbers stay with their dates. If an expiry date was wrong, correct it on the
              page of the product, or use another batch number in the new file.
            </li>
            <li>You can then correct the file and import it again.</li>
          </ul>
          <p>
            It is refused when goods of this import were already sold, moved, reserved, corrected or
            are being counted, when a supplier bill changed their cost, or when the month is closed.
            Then use a stock adjustment instead. If goods of the import are past their expiry date,
            only the owner can undo it.
          </p>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="undo-reason">Reason</Label>
          <Textarea
            id="undo-reason"
            rows={2}
            maxLength={500}
            placeholder="For example: wrong quantities in the file"
            value={reason}
            disabled={undoMut.isPending}
            onChange={(e) => {
              setReason(e.target.value);
              undoKey.current = newKey();
            }}
          />
        </div>
        {error && (
          <Alert variant={unknown ? "warning" : "destructive"}>
            {unknown
              ? "We do not know if it was undone. Press Undo import again; it will not be undone twice."
              : error.message}
          </Alert>
        )}
        <DialogFooter>
          <Button variant="outline" disabled={undoMut.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="destructive"
            disabled={!ready || undoMut.isPending}
            onClick={() => undoMut.mutate()}
          >
            {undoMut.isPending ? "Undoing... this can take a minute" : "Undo import"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
