import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileSpreadsheet, ShieldAlert, Upload } from "lucide-react";
import { useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type { OpeningImportBatch } from "@/types/api";

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

export function OpeningSetupPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canImport = hasPermission("opening:import");
  const canRead = hasPermission("accounting:read");

  const [prodCsv, setProdCsv] = useState("");
  const [prodFile, setProdFile] = useState("");

  const [stockCsv, setStockCsv] = useState("");
  const [stockFile, setStockFile] = useState("");
  const [stockDate, setStockDate] = useState(todayIso());

  const [acctCsv, setAcctCsv] = useState("");
  const [acctFile, setAcctFile] = useState("");
  const [acctDate, setAcctDate] = useState(todayIso());
  const [autoBalance, setAutoBalance] = useState(true);

  const [notice, setNotice] = useState<{ kind: "success" | "destructive"; text: string } | null>(
    null
  );

  const historyQuery = useQuery({
    queryKey: ["opening-imports"],
    queryFn: () => apiRequest<OpeningImportBatch[]>("/setup/imports"),
    enabled: canRead,
  });

  const handleFilePick = (
    file: File | undefined,
    setText: (txt: string) => void,
    setName: (name: string) => void
  ) => {
    if (!file) return;
    setName(file.name);
    const reader = new FileReader();
    reader.onload = () => setText(String(reader.result ?? ""));
    reader.readAsText(file);
  };

  const importProductsMut = useMutation<OpeningImportBatch, ApiError>({
    mutationFn: () =>
      apiRequest<OpeningImportBatch>("/setup/import/products", {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({
          csv_content: prodCsv,
          file_name: prodFile || "products.csv",
        }),
      }),
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["categories"] });
      queryClient.invalidateQueries({ queryKey: ["settings"] });
      queryClient.invalidateQueries({ queryKey: ["opening-imports"] });
      setProdCsv("");
      setProdFile("");
      setNotice({
        kind: "success",
        text: `Imported ${res.row_count} products cleanly in batch ${res.batch_code}.`,
      });
    },
    onError: (err) => setNotice({ kind: "destructive", text: err.message }),
  });

  const importStockMut = useMutation<OpeningImportBatch, ApiError>({
    mutationFn: () =>
      apiRequest<OpeningImportBatch>("/setup/import/opening-stock", {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({
          csv_content: stockCsv,
          file_name: stockFile || "opening_stock.csv",
          as_of_date: stockDate,
        }),
      }),
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["journal-entries"] });
      queryClient.invalidateQueries({ queryKey: ["accounts"] });
      queryClient.invalidateQueries({ queryKey: ["gl-reconcile"] });
      queryClient.invalidateQueries({ queryKey: ["opening-imports"] });
      setStockCsv("");
      setStockFile("");
      setNotice({
        kind: "success",
        text: `Opening warehouse stock ${res.batch_code} imported (${res.row_count} rows, ${formatCurrency(res.total_value, symbol)}) — posted JE ${res.journal_entry_number ?? "none"}. Zero POs/Bills created.`,
      });
    },
    onError: (err) => setNotice({ kind: "destructive", text: err.message }),
  });

  const importBalancesMut = useMutation<OpeningImportBatch, ApiError>({
    mutationFn: () =>
      apiRequest<OpeningImportBatch>("/setup/import/opening-balances", {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({
          as_of_date: acctDate,
          auto_balance_opening_equity: autoBalance,
          csv_content: acctCsv,
          file_name: acctFile || "opening_accounts.csv",
        }),
      }),
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ["journal-entries"] });
      queryClient.invalidateQueries({ queryKey: ["accounts"] });
      queryClient.invalidateQueries({ queryKey: ["gl-reconcile"] });
      queryClient.invalidateQueries({ queryKey: ["opening-imports"] });
      setAcctCsv("");
      setAcctFile("");
      setNotice({
        kind: "success",
        text: `Opening account balances ${res.batch_code} posted (${formatCurrency(res.total_value, symbol)}) via JE ${res.journal_entry_number ?? ""}.`,
      });
    },
    onError: (err) => setNotice({ kind: "destructive", text: err.message }),
  });

  if (!canImport) {
    return (
      <div className="space-y-4">
        <h1 className="text-xl font-semibold tracking-tight">One-Time Opening Setup</h1>
        <Alert variant="destructive">
          <ShieldAlert className="h-4 w-4" /> Administrator (`opening:import`) permission required.
        </Alert>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <FileSpreadsheet className="h-5 w-5 text-primary" />
          One-Time Setup &amp; Opening Import
        </h1>
      </div>

      {notice && <Alert variant={notice.kind}>{notice.text}</Alert>}

      <Tabs defaultValue="products">
        <TabsList>
          <TabsTrigger value="products">1. Products CSV</TabsTrigger>
          <TabsTrigger value="stock">2. Opening Warehouse Stock</TabsTrigger>
          <TabsTrigger value="accounts">3. Opening Account Balances</TabsTrigger>
        </TabsList>

        <TabsContent value="products">
          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <CardTitle className="text-base">Import Catalogue Products (CSV)</CardTitle>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    window.location.href = "/api/setup/templates/products";
                  }}
                >
                  <Download className="h-3.5 w-3.5" />
                  Download Template
                </Button>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <Input
                type="file"
                accept=".csv,text/csv"
                onChange={(e) => handleFilePick(e.target.files?.[0], setProdCsv, setProdFile)}
              />
              <Textarea
                rows={7}
                className="font-mono text-xs"
                placeholder="Paste products CSV or choose a file above..."
                value={prodCsv}
                onChange={(e) => setProdCsv(e.target.value)}
              />
              <Button
                disabled={!prodCsv.trim() || importProductsMut.isPending}
                onClick={() => importProductsMut.mutate()}
              >
                <Upload className="h-4 w-4" />
                {importProductsMut.isPending ? "Importing..." : "Import Products CSV"}
              </Button>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="stock">
          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <CardTitle className="text-base">
                    Import Opening Stock per Warehouse (CSV)
                  </CardTitle>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    window.location.href = "/api/setup/templates/opening_stock";
                  }}
                >
                  <Download className="h-3.5 w-3.5" />
                  Download Template
                </Button>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <Label>As-Of Opening Date *</Label>
                  <Input
                    type="date"
                    value={stockDate}
                    onChange={(e) => setStockDate(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label>CSV File</Label>
                  <Input
                    type="file"
                    accept=".csv,text/csv"
                    onChange={(e) => handleFilePick(e.target.files?.[0], setStockCsv, setStockFile)}
                  />
                </div>
              </div>
              <Textarea
                rows={7}
                className="font-mono text-xs"
                placeholder="sku,warehouse_code,quantity,unit_cost,serial_numbers,notes"
                value={stockCsv}
                onChange={(e) => setStockCsv(e.target.value)}
              />
              <Button
                disabled={!stockCsv.trim() || importStockMut.isPending}
                onClick={() => importStockMut.mutate()}
              >
                <Upload className="h-4 w-4" />
                {importStockMut.isPending ? "Importing..." : "Post Opening Warehouse Stock"}
              </Button>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="accounts">
          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <CardTitle className="text-base">Import Opening Account Balances (CSV)</CardTitle>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    window.location.href = "/api/setup/templates/opening_accounts";
                  }}
                >
                  <Download className="h-3.5 w-3.5" />
                  Download Template
                </Button>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="space-y-1">
                  <Label>As-Of Opening Date *</Label>
                  <Input
                    type="date"
                    value={acctDate}
                    onChange={(e) => setAcctDate(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label>CSV File</Label>
                  <Input
                    type="file"
                    accept=".csv,text/csv"
                    onChange={(e) => handleFilePick(e.target.files?.[0], setAcctCsv, setAcctFile)}
                  />
                </div>
                <div className="flex items-end pb-2">
                  <label className="flex items-center gap-2 text-sm font-medium">
                    <input
                      type="checkbox"
                      checked={autoBalance}
                      onChange={(e) => setAutoBalance(e.target.checked)}
                    />
                    Auto-balance into Opening Balance Equity (3000)
                  </label>
                </div>
              </div>
              <Textarea
                rows={7}
                className="font-mono text-xs"
                placeholder="account_code,debit,credit,description"
                value={acctCsv}
                onChange={(e) => setAcctCsv(e.target.value)}
              />
              <Button
                disabled={!acctCsv.trim() || importBalancesMut.isPending}
                onClick={() => importBalancesMut.mutate()}
              >
                <Upload className="h-4 w-4" />
                {importBalancesMut.isPending ? "Posting..." : "Post Opening GL Balances"}
              </Button>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Setup Import History</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Batch Code</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>File</TableHead>
                <TableHead>As-Of Date</TableHead>
                <TableHead className="text-right">Rows</TableHead>
                <TableHead className="text-right">Value Posted</TableHead>
                <TableHead>Journal Entry</TableHead>
                <TableHead>Imported By</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(historyQuery.data ?? []).length === 0 ? (
                <TableRow>
                  <TableCell
                    colSpan={8}
                    className="py-6 text-center text-sm text-muted-foreground"
                  >
                    No opening setup imports recorded yet.
                  </TableCell>
                </TableRow>
              ) : (
                historyQuery.data?.map((b) => (
                  <TableRow key={b.id}>
                    <TableCell className="font-mono text-xs font-medium">
                      {b.batch_code}
                    </TableCell>
                    <TableCell>
                      <Badge variant="outline" className="text-xs capitalize">
                        {b.import_type.replace(/_/g, " ")}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {b.file_name ?? "—"}
                    </TableCell>
                    <TableCell className="font-mono text-xs">
                      {b.as_of_date ?? "—"}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      {b.row_count}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      {formatCurrency(b.total_value, symbol)}
                    </TableCell>
                    <TableCell className="font-mono text-xs">
                      {b.journal_entry_number ?? "—"}
                    </TableCell>
                    <TableCell className="text-xs">
                      {b.imported_by_username}
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
