import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { apiRequestWithScope, downloadApiFile } from "@/lib/api";
import { branchScopeLabel } from "@/lib/branch";
import { COST_FIELDS, useCanSeeCosts } from "@/lib/costs";

export interface ReportOption {
  key: string;
  label: string;
  endpoint: string;
}

const CORE_REPORTS: ReportOption[] = [
  { key: "valuation", label: "Inventory Valuation (Loose Assets)", endpoint: "/reports/valuation" },
  {
    key: "warehouse-valuation",
    label: "Warehouse Valuation (Per-Location WAC)",
    endpoint: "/reports/warehouse-valuation",
  },
  {
    key: "embedded-valuation",
    label: "Loose vs. Embedded Component Valuation",
    endpoint: "/reports/embedded-valuation",
  },
  {
    key: "shipments-cogs",
    label: "Shipped COGS & Gross Margin",
    endpoint: "/reports/shipments/cogs",
  },
  {
    key: "purchase-orders",
    label: "Purchase Orders Summary",
    endpoint: "/reports/purchase-orders",
  },
  {
    key: "open-po-items",
    label: "Open PO Items (On Order)",
    endpoint: "/reports/open-po-items",
  },
  {
    key: "recurring-services",
    label: "Recurring Services & Renewals (12-Mo)",
    endpoint: "/reports/recurring-services",
  },
  { key: "loose-stock", label: "Loose Stock Report", endpoint: "/reports/loose-stock" },
  {
    key: "embedded-components",
    label: "Embedded Components (Grouped)",
    endpoint: "/reports/embedded-components",
  },
  {
    key: "total-accounted",
    label: "Total Accounted Components",
    endpoint: "/reports/total-accounted",
  },
  { key: "low-stock", label: "Low-Stock Report", endpoint: "/reports/low-stock" },
  {
    key: "manufacturing-history",
    label: "Manufacturing & Assembly History",
    endpoint: "/reports/manufacturing-history",
  },
  { key: "where-used", label: "Component Usage / Where-Used", endpoint: "/reports/where-used" },
  {
    key: "serial-traceability",
    label: "Serial Number Traceability",
    endpoint: "/reports/serial-traceability",
  },
  {
    key: "shipments-history",
    label: "Shipment History",
    endpoint: "/reports/shipments/history",
  },
  {
    key: "shipments-in-transit",
    label: "Items Currently In Transit",
    endpoint: "/reports/shipments/in-transit",
  },
  {
    key: "shipments-delivered",
    label: "Delivered Machines & Modules",
    endpoint: "/reports/shipments/delivered",
  },
  {
    key: "shipments-by-vendor",
    label: "Shipped Items by Vendor / Recipient",
    endpoint: "/reports/shipments/by-vendor",
  },
  {
    key: "shipments-by-serial",
    label: "Shipment History by Serial Number",
    endpoint: "/reports/shipments/by-serial",
  },
  {
    key: "shipments-by-recipient",
    label: "Shipment History by Recipient",
    endpoint: "/reports/shipments/by-recipient",
  },
  {
    key: "shipments-returns",
    label: "Returned Shipments",
    endpoint: "/reports/shipments/returns",
  },
];

export function ReportsPage({ extraReports = [] }: { extraReports?: ReportOption[] }) {
  const allReports = [...CORE_REPORTS, ...extraReports];
  const [selectedKey, setSelectedKey] = useState(allReports[0].key);
  const [exportError, setExportError] = useState<string | null>(null);
  const current = allReports.find((r) => r.key === selectedKey) ?? allReports[0];
  const canSeeCosts = useCanSeeCosts();

  const reportQuery = useQuery({
    queryKey: ["report", current.key],
    queryFn: () => apiRequestWithScope<Array<Record<string, unknown>>>(current.endpoint),
  });

  const rows = reportQuery.data?.data ?? [];
  const scopeLabel = branchScopeLabel(reportQuery.data?.branchScope);
  // Without costs:read the API blanks cost columns; drop them instead of showing empty cells.
  const columns = (rows.length > 0 ? Object.keys(rows[0]) : []).filter(
    (col) => canSeeCosts || !COST_FIELDS.has(col)
  );

  // Fetch (not a plain link) so the export carries the active branch header.
  const downloadCsv = () => {
    const sep = current.endpoint.includes("?") ? "&" : "?";
    setExportError(null);
    void downloadApiFile(`${current.endpoint}${sep}export=csv`, `${current.key}.csv`).catch(
      (err: Error) => setExportError(err.message)
    );
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Reports</h1>
        </div>
        <div className="flex items-center gap-2">
          <Select
            className="w-72"
            value={selectedKey}
            onChange={(e) => setSelectedKey(e.target.value)}
          >
            {allReports.map((r) => (
              <option key={r.key} value={r.key}>
                {r.label}
              </option>
            ))}
          </Select>
          <Button variant="outline" onClick={downloadCsv}>
            <Download className="h-4 w-4" />
            Export CSV
          </Button>
        </div>
      </div>

      {exportError && <Alert variant="destructive">{exportError}</Alert>}
      {reportQuery.isError && (
        <Alert variant="destructive">{reportQuery.error.message}</Alert>
      )}

      <Card>
        <CardHeader>
          <CardTitle>{current.label}</CardTitle>
          {scopeLabel && (
            <p className="text-xs text-muted-foreground">Branches: {scopeLabel}</p>
          )}
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                {columns.map((col) => (
                  <TableHead key={col} className="capitalize">
                    {col.replace(/_/g, " ")}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {reportQuery.isLoading && (
                <TableRow>
                  <TableCell colSpan={Math.max(1, columns.length)} className="py-8 text-center text-muted-foreground">
                    Generating report...
                  </TableCell>
                </TableRow>
              )}
              {!reportQuery.isLoading && rows.length === 0 && (
                <TableRow>
                  <TableCell colSpan={Math.max(1, columns.length)} className="py-8 text-center text-muted-foreground">
                    No records found for this report.
                  </TableCell>
                </TableRow>
              )}
              {rows.map((row, idx) => (
                <TableRow key={idx}>
                  {columns.map((col) => (
                    <TableCell key={col} className="text-xs">
                      {String(row[col] ?? "—")}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
