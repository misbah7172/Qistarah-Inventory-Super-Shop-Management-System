import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, GitBranch, Layers, Printer } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { formatItemType, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import { LabelPrintDialog } from "@/features/scanner/LabelPrintDialog";
import { apiRequest } from "@/lib/api";
import {
  formatSerialStatus,
  serialDetailUrl,
  serialStatusVariant,
} from "@/lib/serialUtils";
import type { GenealogyChildNode, SerialDetail } from "@/types/api";

function flattenChildNodes(
  nodes: GenealogyChildNode[],
  parentLabel?: string
): Array<{ node: GenealogyChildNode; attachedUnder: string }> {
  const flat: Array<{ node: GenealogyChildNode; attachedUnder: string }> = [];
  for (const node of nodes) {
    flat.push({ node, attachedUnder: parentLabel ?? "Direct Assembly" });
    if (node.children.length > 0) {
      const nextParent = node.serial_number
        ? `${node.serial_number} (${node.sku})`
        : `${node.sku} — ${node.name}`;
      flat.push(...flattenChildNodes(node.children, nextParent));
    }
  }
  return flat;
}

function GenealogyBranch({
  node,
  depth = 0,
}: {
  node: GenealogyChildNode;
  depth?: number;
}) {
  return (
    <div className={depth > 0 ? "ml-5 border-l pl-3 pt-2" : "pt-2"}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Link
          to={`/inventory/${node.item_id}`}
          className="font-mono text-xs font-semibold text-primary hover:underline"
        >
          {node.sku}
        </Link>
        <span>{node.name}</span>
        <Badge variant="outline">{formatItemType(node.item_type)}</Badge>
        <Badge variant="secondary" className="font-mono">
          Qty: {formatNumber(node.quantity)}
        </Badge>
        {node.serial_number && (
          <Link to={serialDetailUrl(node.serial_number)}>
            <Badge variant="default" className="font-mono">
              {node.serial_number}
            </Badge>
          </Link>
        )}
      </div>
      {node.children.map((c, idx) => (
        <GenealogyBranch key={`${node.item_id}-${idx}`} node={c} depth={depth + 1} />
      ))}
    </div>
  );
}

export function SerialDetailPage() {
  const params = useParams<{ "*": string; serialNumber?: string }>();
  const rawParam = params["*"] ?? params.serialNumber ?? "";
  let serialNumber = rawParam;
  try {
    serialNumber = decodeURIComponent(rawParam);
  } catch {
    serialNumber = rawParam;
  }

  const { hasPermission } = useAuth();
  const [printOpen, setPrintOpen] = useState(false);

  const detailQuery = useQuery({
    queryKey: ["serial", serialNumber],
    queryFn: () =>
      apiRequest<SerialDetail>(
        `/serials/lookup?serial_number=${encodeURIComponent(serialNumber)}`
      ),
    enabled: Boolean(serialNumber),
  });

  if (detailQuery.isLoading) {
    return <div className="text-sm text-muted-foreground">Loading serial record...</div>;
  }

  if (detailQuery.isError || !detailQuery.data) {
    return (
      <Alert variant="destructive">
        {detailQuery.error?.message ?? "Serial unit not found."}
      </Alert>
    );
  }

  const su = detailQuery.data;
  const flatChildren = flattenChildNodes(su.child_tree, `${su.serial_number} (${su.item_sku})`);
  const parentChain = su.parent_chain ?? [];
  const backLink =
    su.item_type === "goods" || su.item_type === "component"
      ? { to: "/inventory", label: "Back to Inventory" }
      : su.item_type === "finished_device"
        ? { to: "/devices", label: "Back to Machines" }
        : { to: "/modules", label: "Back to Modules & Serials" };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <Link
            to={backLink.to}
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            {backLink.label}
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-mono text-xl font-semibold tracking-tight">{su.serial_number}</h1>
            <Badge variant="outline">{formatItemType(su.item_type)}</Badge>
            <Badge variant={serialStatusVariant(su.status)}>
              {formatSerialStatus(su.status)}
            </Badge>
          </div>
          <p className="text-sm text-muted-foreground">
            <Link to={`/inventory/${su.item_id}`} className="font-medium text-primary hover:underline">
              {su.item_name}
            </Link>{" "}
            (<span className="font-mono">{su.item_sku}</span>)
          </p>
        </div>

        {hasPermission("labels:reprint") && (
          <Button variant="outline" size="sm" onClick={() => setPrintOpen(true)}>
            <Printer className="h-3.5 w-3.5" />
            Reprint Label
          </Button>
        )}
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Source / Manufacturing Batch</CardDescription>
            <CardTitle className="font-mono text-base">
              {su.batch_code ?? "Received Stock"}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Current Location</CardDescription>
            <CardTitle className="font-mono text-base">
              {su.location_code ??
                (su.status === "consumed_in_assembly" ? "Installed in Assembly" : "External")}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Barcode Identity</CardDescription>
            <CardTitle className="font-mono text-base">{su.barcode_value ?? su.serial_number}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>
              {su.root_machine_serial && su.root_machine_serial !== su.parent_serial_number
                ? "Installed in Root Machine"
                : "Attached Inside Parent"}
            </CardDescription>
            <CardTitle className="font-mono text-base">
              {su.root_machine_serial ? (
                <Link
                  to={serialDetailUrl(su.root_machine_serial)}
                  className="text-primary hover:underline"
                >
                  {su.root_machine_serial}
                </Link>
              ) : su.parent_serials.length > 0 ? (
                su.parent_serials.map((ps) => (
                  <Link
                    key={ps}
                    to={serialDetailUrl(ps)}
                    className="mr-2 text-primary hover:underline"
                  >
                    {ps}
                  </Link>
                ))
              ) : (
                "—"
              )}
            </CardTitle>
          </CardHeader>
        </Card>
      </div>

      {parentChain.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Layers className="h-4 w-4 text-primary" />
              Installed / Attachment Hierarchy
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap items-center gap-2 text-sm">
            <Badge variant="outline" className="font-mono">
              {su.serial_number} ({su.item_sku})
            </Badge>
            {parentChain.map((parent) => (
              <div key={parent.serial_number} className="flex items-center gap-2">
                <span className="text-muted-foreground">→ Inside</span>
                <Link to={serialDetailUrl(parent.serial_number)}>
                  <Badge variant="default" className="font-mono">
                    {parent.serial_number} — {parent.item_name} ({formatItemType(parent.item_type)})
                  </Badge>
                </Link>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <GitBranch className="h-4 w-4" />
            Component &amp; Sub-Module Breakdown
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {su.child_tree.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              {["goods", "component", "factory_module"].includes(su.item_type)
                ? "Standalone received unit (no child parts built in-house)."
                : "No child components recorded."}
            </p>
          ) : (
            <>
              <div>{su.child_tree.map((node, i) => <GenealogyBranch key={i} node={node} />)}</div>

              {flatChildren.length > 0 && (
                <div className="overflow-hidden rounded-md border">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Part / Module</TableHead>
                        <TableHead>Type</TableHead>
                        <TableHead>Serial Number</TableHead>
                        <TableHead>Attached Under</TableHead>
                        <TableHead className="text-right">Qty</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {flatChildren.map(({ node, attachedUnder }, idx) => (
                        <TableRow key={`${node.item_id}-${node.serial_number ?? idx}`}>
                          <TableCell>
                            <Link
                              to={`/inventory/${node.item_id}`}
                              className="font-medium text-primary hover:underline"
                            >
                              {node.name}
                            </Link>
                            <div className="font-mono text-xs text-muted-foreground">
                              {node.sku}
                            </div>
                          </TableCell>
                          <TableCell>
                            <Badge variant="outline">{formatItemType(node.item_type)}</Badge>
                          </TableCell>
                          <TableCell className="font-mono text-xs">
                            {node.serial_number ? (
                              <Link
                                to={serialDetailUrl(node.serial_number)}
                                className="font-semibold text-primary hover:underline"
                              >
                                {node.serial_number}
                              </Link>
                            ) : (
                              <span className="text-muted-foreground">Non-serialized</span>
                            )}
                          </TableCell>
                          <TableCell className="font-mono text-xs text-muted-foreground">
                            {attachedUnder}
                          </TableCell>
                          <TableCell className="text-right font-mono text-xs">
                            {formatNumber(node.quantity)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </>
          )}
        </CardContent>
      </Card>

      {su.shipment_history.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Shipment History</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {su.shipment_history.map((sh, i) => (
              <div
                key={i}
                className="flex flex-wrap items-center justify-between gap-2 rounded border p-2.5 text-sm"
              >
                <div>
                  <Link
                    to={`/shipments/${String(sh.shipment_id)}`}
                    className="font-mono font-semibold text-primary hover:underline"
                  >
                    {String(sh.shipment_code)}
                  </Link>{" "}
                  — {String(sh.recipient_name)} ({String(sh.city)}, {String(sh.country)})
                </div>
                <Badge variant="outline">{String(sh.status).replace(/_/g, " ")}</Badge>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      <LabelPrintDialog
        open={printOpen}
        onOpenChange={setPrintOpen}
        isReprint
        labels={[
          {
            title: su.item_name,
            subtitle: `Batch ${su.batch_code ?? "Received"}`,
            code: su.serial_number,
            sku: su.item_sku,
          },
        ]}
      />
    </div>
  );
}
