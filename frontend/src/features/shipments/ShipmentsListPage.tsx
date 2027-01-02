import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Search, Trash2, Truck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { formatNumber } from "@/components/common/StockStatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type { Recipient, ShipmentSummary } from "@/types/api";

export function shipmentStatusVariant(
  status: string
): "default" | "secondary" | "success" | "warning" | "destructive" | "outline" {
  switch (status) {
    case "delivered":
      return "success";
    case "prepared":
    case "dispatched":
    case "in_transit":
    case "out_for_delivery":
      return "default";
    case "delivery_failed":
    case "returned":
    case "cancelled":
      return "destructive";
    default:
      return "secondary";
  }
}

export function ShipmentsListPage() {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canPrepare = hasPermission("shipments:prepare");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [recipientId, setRecipientId] = useState("");
  const [itemType, setItemType] = useState("");
  const [courier, setCourier] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [deleteDraftTarget, setDeleteDraftTarget] = useState<ShipmentSummary | null>(null);
  const [deleteDraftErr, setDeleteDraftErr] = useState<string | null>(null);

  const deleteDraftMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/shipments/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteDraftTarget(null);
      setDeleteDraftErr(null);
      queryClient.invalidateQueries({ queryKey: ["shipments"] });
    },
    onError: (err) => setDeleteDraftErr(err.message),
  });

  const recipientsQuery = useQuery({
    queryKey: ["recipients"],
    queryFn: () => apiRequest<Recipient[]>("/recipients"),
  });

  const shipmentsQuery = useQuery({
    queryKey: [
      "shipments",
      { search, statusFilter, recipientId, itemType, courier, dateFrom, dateTo },
    ],
    queryFn: () => {
      const p = new URLSearchParams();
      if (search.trim()) p.set("search", search.trim());
      if (statusFilter) p.set("status_filter", statusFilter);
      if (recipientId) p.set("recipient_id", recipientId);
      if (itemType) p.set("item_type", itemType);
      if (courier.trim()) p.set("courier", courier.trim());
      if (dateFrom) p.set("date_from", dateFrom);
      if (dateTo) p.set("date_to", dateTo);
      return apiRequest<ShipmentSummary[]>(`/shipments?${p.toString()}`);
    },
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Shipments</h1>
        </div>
        {hasPermission("shipments:prepare") && (
          <Link to="/shipments/new">
            <Button>
              <Plus className="h-4 w-4" />
              New Shipment
            </Button>
          </Link>
        )}
      </div>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm font-medium">Filter Shipments</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-6">
            <div className="relative lg:col-span-2">
              <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                className="pl-9"
                placeholder="Shipment ID, recipient, tracking #..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>

            <Select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
              <option value="">All Statuses</option>
              <option value="draft">Draft</option>
              <option value="prepared">Prepared</option>
              <option value="dispatched">Dispatched</option>
              <option value="in_transit">In Transit</option>
              <option value="out_for_delivery">Out for Delivery</option>
              <option value="delivered">Delivered</option>
              <option value="delivery_failed">Delivery Failed</option>
              <option value="returned">Returned</option>
              <option value="cancelled">Cancelled</option>
            </Select>

            <Select value={recipientId} onChange={(e) => setRecipientId(e.target.value)}>
              <option value="">All Recipients</option>
              {(recipientsQuery.data ?? []).map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name}
                </option>
              ))}
            </Select>

            <Select value={itemType} onChange={(e) => setItemType(e.target.value)}>
              <option value="">All Item Types</option>
              <option value="custom_module">Custom Module</option>
              <option value="finished_device">Finished Machine</option>
              <option value="service">Service</option>
            </Select>

            <Input
              placeholder="Courier..."
              value={courier}
              onChange={(e) => setCourier(e.target.value)}
            />

            <Input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
            <Input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Shipment ID</TableHead>
                <TableHead>Recipient</TableHead>
                <TableHead>Destination</TableHead>
                <TableHead>Courier / Tracking</TableHead>
                <TableHead className="text-right">Units</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Date</TableHead>
                {canPrepare && <TableHead className="text-right">Action</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {(shipmentsQuery.data ?? []).length === 0 ? (
                <TableRow>
                  <TableCell colSpan={canPrepare ? 8 : 7} className="py-8 text-center text-muted-foreground">
                    No shipments found.
                  </TableCell>
                </TableRow>
              ) : (
                shipmentsQuery.data?.map((sh) => (
                  <TableRow key={sh.id}>
                    <TableCell className="font-mono text-xs font-semibold">
                      <Link
                        to={`/shipments/${sh.id}`}
                        className="inline-flex items-center gap-1.5 text-primary hover:underline"
                      >
                        <Truck className="h-3.5 w-3.5" />
                        {sh.shipment_code}
                      </Link>
                    </TableCell>
                    <TableCell>
                      <div className="font-medium">{sh.snap_recipient_name}</div>
                      {sh.snap_company_name && (
                        <div className="text-xs text-muted-foreground">
                          {sh.snap_company_name}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-sm">
                      {sh.snap_city}, {sh.snap_country}
                    </TableCell>
                    <TableCell className="text-xs">
                      <div>{sh.courier_name ?? "—"}</div>
                      <div className="font-mono text-muted-foreground">
                        {sh.tracking_number ?? ""}
                      </div>
                    </TableCell>
                    <TableCell className="text-right font-mono">
                      {formatNumber(sh.total_quantity)}
                    </TableCell>
                    <TableCell>
                      <Badge variant={shipmentStatusVariant(sh.status)} className="capitalize">
                        {sh.status.replace(/_/g, " ")}
                      </Badge>
                    </TableCell>
                    <TableCell data-sort={sh.shipment_date ?? sh.created_at} className="text-xs text-muted-foreground">
                      {sh.shipment_date ?? new Date(sh.created_at).toLocaleDateString()}
                    </TableCell>
                    {canPrepare && (
                      <TableCell className="text-right">
                        {sh.status === "draft" && (
                          <Button
                            size="sm"
                            variant="ghost"
                            className="text-destructive hover:text-destructive"
                            onClick={() => {
                              setDeleteDraftErr(null);
                              setDeleteDraftTarget(sh);
                            }}
                            title="Delete draft shipment"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        )}
                      </TableCell>
                    )}
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <ConfirmDeleteDialog
        open={Boolean(deleteDraftTarget)}
        onOpenChange={(o) => !o && setDeleteDraftTarget(null)}
        title={`Delete Draft — ${deleteDraftTarget?.shipment_code ?? ""}`}
        description="Delete this draft shipment permanently? No stock has been reserved or deducted yet."
        error={deleteDraftErr}
        isDeleting={deleteDraftMut.isPending}
        onConfirm={() => deleteDraftTarget && deleteDraftMut.mutate(deleteDraftTarget.id)}
      />
    </div>
  );
}
