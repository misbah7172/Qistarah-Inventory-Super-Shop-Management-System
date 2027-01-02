import { AlertOctagon, Download, Search, Wrench } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { downloadCsvFile } from "@/lib/csvExport";
import {
  formatSerialStatus,
  serialDetailUrl,
  serialStatusVariant,
} from "@/lib/serialUtils";
import type { SerialUnit } from "@/types/api";

interface SerialsTableCardProps {
  title: string;
  description?: string;
  itemLabel: string;
  exportFilename: string;
  serials: SerialUnit[];
  isLoading?: boolean;
  emptyMessage: string;
  showParentColumns?: boolean;
  canDisassemble?: boolean;
  onDisassemble?: (su: SerialUnit) => void;
  onMarkDefect?: (su: SerialUnit) => void;
}

export function SerialsTableCard({
  title,
  description,
  itemLabel,
  exportFilename,
  serials,
  isLoading = false,
  emptyMessage,
  showParentColumns = true,
  canDisassemble = false,
  onDisassemble,
  onMarkDefect,
}: SerialsTableCardProps) {
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return serials.filter((su) => {
      if (statusFilter && su.status !== statusFilter) return false;
      if (!q) return true;
      return [
        su.serial_number,
        su.item_sku,
        su.item_name,
        su.batch_code ?? "",
        su.location_code ?? "",
        su.parent_serial_number ?? "",
        su.root_machine_serial ?? "",
      ]
        .join(" ")
        .toLowerCase()
        .includes(q);
    });
  }, [serials, search, statusFilter]);

  const inStockCount = serials.filter((s) => s.status === "in_stock").length;
  const attachedCount = serials.filter((s) => s.status === "consumed_in_assembly").length;

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <div>
          <CardTitle>{title}</CardTitle>
          {description && <CardDescription>{description}</CardDescription>}
          <div className="mt-1 flex flex-wrap gap-2 text-xs text-muted-foreground">
            <span>Total: {serials.length}</span>
            <span>•</span>
            <span className="text-emerald-700">Available (In Stock): {inStockCount}</span>
            {showParentColumns && (
              <>
                <span>•</span>
                <span>Attached in Modules/Machines: {attachedCount}</span>
              </>
            )}
          </div>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() =>
            downloadCsvFile(
              exportFilename,
              [
                "serial_number",
                "item_sku",
                "item_name",
                "item_type",
                "batch_code",
                "location_code",
                "status",
                "parent_serial_number",
                "parent_item_sku",
                "root_machine_serial",
                "root_machine_sku",
                "child_count",
              ],
              filtered.map((su) => ({
                serial_number: su.serial_number,
                item_sku: su.item_sku,
                item_name: su.item_name,
                item_type: su.item_type,
                batch_code: su.batch_code ?? "",
                location_code: su.location_code ?? "",
                status: su.status,
                parent_serial_number: su.parent_serial_number ?? "",
                parent_item_sku: su.parent_item_sku ?? "",
                root_machine_serial: su.root_machine_serial ?? "",
                root_machine_sku: su.root_machine_sku ?? "",
                child_count: su.child_count ?? 0,
              }))
            )
          }
        >
          <Download className="h-4 w-4" />
          Export CSV
        </Button>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <div className="relative sm:col-span-2">
            <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              className="pl-9"
              placeholder="Search S/N, SKU, name, or attached module/machine S/N..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <Select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">All Statuses</option>
            <option value="in_stock">In Stock (Available)</option>
            <option value="consumed_in_assembly">Attached (In Assembly)</option>
            <option value="reserved">Reserved (Shipment)</option>
            <option value="shipped">Shipped</option>
            <option value="delivered">Delivered</option>
            <option value="damaged">Damaged</option>
            <option value="scrapped">Scrapped</option>
            <option value="disassembled">Disassembled</option>
          </Select>
        </div>

        <div className="overflow-hidden rounded-md border">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Serial Number</TableHead>
                <TableHead>{itemLabel}</TableHead>
                <TableHead>Source / Batch</TableHead>
                <TableHead>Location</TableHead>
                <TableHead>Status</TableHead>
                {showParentColumns && <TableHead>Attached Inside (Module / Machine)</TableHead>}
                {canDisassemble && <TableHead className="text-right">Actions</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {isLoading ? (
                <TableRow>
                  <TableCell
                    colSpan={5 + (showParentColumns ? 1 : 0) + (canDisassemble ? 1 : 0)}
                    className="py-8 text-center text-muted-foreground"
                  >
                    Loading serial records...
                  </TableCell>
                </TableRow>
              ) : filtered.length === 0 ? (
                <TableRow>
                  <TableCell
                    colSpan={5 + (showParentColumns ? 1 : 0) + (canDisassemble ? 1 : 0)}
                    className="py-8 text-center text-muted-foreground"
                  >
                    {emptyMessage}
                  </TableCell>
                </TableRow>
              ) : (
                filtered.map((su) => (
                  <TableRow key={su.id}>
                    <TableCell className="font-mono text-xs font-semibold">
                      <Link
                        to={serialDetailUrl(su.serial_number)}
                        className="text-primary hover:underline"
                      >
                        {su.serial_number}
                      </Link>
                      {Number(su.child_count ?? 0) > 0 && (
                        <div className="font-sans text-[11px] font-normal text-muted-foreground">
                          Contains {su.child_count} tracked unit(s)
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <Link
                        to={`/inventory/${su.item_id}`}
                        className="font-medium hover:underline"
                      >
                        {su.item_name}
                      </Link>
                      <div className="font-mono text-xs text-muted-foreground">
                        {su.item_sku}
                      </div>
                    </TableCell>
                    <TableCell className="font-mono text-xs">
                      {su.batch_code ?? "Received"}
                    </TableCell>
                    <TableCell className="font-mono text-xs">
                      {su.location_code ?? "—"}
                    </TableCell>
                    <TableCell>
                      <Badge variant={serialStatusVariant(su.status)}>
                        {formatSerialStatus(su.status)}
                      </Badge>
                    </TableCell>
                    {showParentColumns && (
                      <TableCell className="text-xs">
                        {su.parent_serial_number ? (
                          <div className="space-y-0.5">
                            <div>
                              <Link
                                to={serialDetailUrl(su.parent_serial_number)}
                                className="font-mono font-semibold text-primary hover:underline"
                              >
                                {su.parent_serial_number}
                              </Link>{" "}
                              {su.parent_item_name && (
                                <span className="text-muted-foreground">
                                  ({su.parent_item_name})
                                </span>
                              )}
                            </div>
                            {su.root_machine_serial &&
                              su.root_machine_serial !== su.parent_serial_number && (
                                <div className="text-[11px] text-muted-foreground">
                                  Machine:{" "}
                                  <Link
                                    to={serialDetailUrl(su.root_machine_serial)}
                                    className="font-mono font-medium text-primary hover:underline"
                                  >
                                    {su.root_machine_serial}
                                  </Link>
                                </div>
                              )}
                          </div>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </TableCell>
                    )}
                    {canDisassemble && (
                      <TableCell className="text-right">
                        {su.status === "in_stock" && (
                          <div className="inline-flex gap-1">
                            {onDisassemble && (
                              <Button
                                variant="outline"
                                size="sm"
                                onClick={() => onDisassemble(su)}
                              >
                                <Wrench className="h-3.5 w-3.5" />
                                Disassemble
                              </Button>
                            )}
                            {onMarkDefect && (
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => onMarkDefect(su)}
                                title="Mark damaged or scrapped"
                              >
                                <AlertOctagon className="h-3.5 w-3.5 text-destructive" />
                              </Button>
                            )}
                          </div>
                        )}
                      </TableCell>
                    )}
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </div>
      </CardContent>
    </Card>
  );
}
