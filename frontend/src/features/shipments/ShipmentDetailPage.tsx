import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  CheckCircle2,
  FilePlus2,
  FileText,
  MapPin,
  Printer,
  RotateCcw,
  Trash2,
  Truck,
  XCircle,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { formatCurrency, formatItemType, formatNumber } from "@/components/common/StockStatusBadge";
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ShipmentLabelDialog } from "@/features/shipments/ShipmentLabelDialog";
import { ShipmentPackingSlipDialog } from "@/features/shipments/ShipmentPackingSlipDialog";
import { shipmentStatusVariant } from "@/features/shipments/ShipmentsListPage";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { serialDetailUrl } from "@/lib/serialUtils";
import type { ReturnCondition, ShipmentDetail, ShipmentStatus } from "@/types/api";

const NEXT_STATUS_OPTIONS: Record<string, ShipmentStatus[]> = {
  dispatched: ["in_transit", "out_for_delivery", "delivered"],
  in_transit: ["out_for_delivery", "delivery_failed", "delivered"],
  out_for_delivery: ["delivered", "delivery_failed"],
  delivery_failed: ["out_for_delivery"],
};

export function ShipmentDetailPage() {
  const { shipmentId } = useParams<{ shipmentId: string }>();
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const [labelOpen, setLabelOpen] = useState(false);
  const [packingSlipOpen, setPackingSlipOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [dispatchOpen, setDispatchOpen] = useState(false);
  const [trackingOpen, setTrackingOpen] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [returnOpen, setReturnOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);

  const [courier, setCourier] = useState("");
  const [trackingNum, setTrackingNum] = useState("");
  const [locationText, setLocationText] = useState("");
  const [descriptionText, setDescriptionText] = useState("");
  const [nextStatus, setNextStatus] = useState<ShipmentStatus>("in_transit");
  const [cancelReason, setCancelReason] = useState("");

  const [returnReason, setReturnReason] = useState("");
  const [returnLines, setReturnLines] = useState<
    Array<{
      item_id: string;
      serial_number?: string;
      quantity: string;
      condition: ReturnCondition;
      include: boolean;
    }>
  >([]);

  const [confirmKey] = useState(() =>
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `shp-${Date.now()}`
  );

  const detailQuery = useQuery({
    queryKey: ["shipment", shipmentId],
    queryFn: () => apiRequest<ShipmentDetail>(`/shipments/${shipmentId}`),
    enabled: Boolean(shipmentId),
  });

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["shipment", shipmentId] });
    queryClient.invalidateQueries({ queryKey: ["shipments"] });
    queryClient.invalidateQueries({ queryKey: ["items"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["movements"] });
    queryClient.invalidateQueries({ queryKey: ["serials"] });
  };

  const confirmMut = useMutation<ShipmentDetail, ApiError>({
    mutationFn: () =>
      apiRequest<ShipmentDetail>(`/shipments/${shipmentId}/confirm`, {
        method: "POST",
        headers: { "Idempotency-Key": confirmKey },
      }),
    onSuccess: () => {
      setConfirmOpen(false);
      invalidateAll();
    },
  });

  const dispatchMut = useMutation<ShipmentDetail, ApiError>({
    mutationFn: () =>
      apiRequest<ShipmentDetail>(`/shipments/${shipmentId}/dispatch`, {
        method: "POST",
        body: JSON.stringify({
          courier_name: courier.trim() || null,
          tracking_number: trackingNum.trim() || null,
          location: locationText.trim() || null,
          description: descriptionText.trim() || null,
        }),
      }),
    onSuccess: () => {
      setDispatchOpen(false);
      invalidateAll();
    },
  });

  const statusMut = useMutation<ShipmentDetail, ApiError>({
    mutationFn: () =>
      apiRequest<ShipmentDetail>(`/shipments/${shipmentId}/status`, {
        method: "POST",
        body: JSON.stringify({
          status: nextStatus,
          location: locationText.trim() || null,
          description: descriptionText.trim() || null,
        }),
      }),
    onSuccess: () => {
      setTrackingOpen(false);
      invalidateAll();
    },
  });

  const checkpointMut = useMutation<ShipmentDetail, ApiError>({
    mutationFn: () =>
      apiRequest<ShipmentDetail>(`/shipments/${shipmentId}/tracking`, {
        method: "POST",
        body: JSON.stringify({
          location: locationText.trim(),
          description: descriptionText.trim(),
        }),
      }),
    onSuccess: () => {
      setTrackingOpen(false);
      invalidateAll();
    },
  });

  const deleteDraftMut = useMutation<void, ApiError>({
    mutationFn: () =>
      apiRequest(`/shipments/${shipmentId}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      setDeleteOpen(false);
      queryClient.invalidateQueries({ queryKey: ["shipments"] });
      navigate("/shipments");
    },
    onError: (err) => setDeleteErr(err.message),
  });

  const cancelMut = useMutation<ShipmentDetail, ApiError>({
    mutationFn: () =>
      apiRequest<ShipmentDetail>(`/shipments/${shipmentId}/cancel`, {
        method: "POST",
        body: JSON.stringify({ reason: cancelReason.trim() }),
      }),
    onSuccess: () => {
      setCancelOpen(false);
      invalidateAll();
    },
  });

  const returnMut = useMutation<ShipmentDetail, ApiError>({
    mutationFn: () =>
      apiRequest<ShipmentDetail>(`/shipments/${shipmentId}/return`, {
        method: "POST",
        body: JSON.stringify({
          reason: returnReason.trim(),
          items: returnLines
            .filter((l) => l.include)
            .map((l) => ({
              item_id: l.item_id,
              serial_number: l.serial_number ?? null,
              quantity: l.quantity,
              condition: l.condition,
            })),
        }),
      }),
    onSuccess: () => {
      setReturnOpen(false);
      invalidateAll();
    },
  });

  const releaseMut = useMutation<
    ShipmentDetail,
    ApiError,
    { returnItemId: string; action: "release_to_stock" | "quarantine_defect" | "scrap" }
  >({
    mutationFn: ({ returnItemId, action }) =>
      apiRequest<ShipmentDetail>(
        `/shipments/${shipmentId}/return-items/${returnItemId}/release`,
        {
          method: "POST",
          body: JSON.stringify({ action }),
        }
      ),
    onSuccess: invalidateAll,
  });

  if (detailQuery.isLoading) {
    return <div className="text-sm text-muted-foreground">Loading shipment...</div>;
  }
  if (detailQuery.isError || !detailQuery.data) {
    return (
      <Alert variant="destructive">
        {detailQuery.error?.message ?? "Unable to load shipment."}
      </Alert>
    );
  }

  const sh = detailQuery.data;
  const nextStatuses = NEXT_STATUS_OPTIONS[sh.status] ?? [];
  const canConfirm = hasPermission("shipments:confirm") && sh.status === "draft";
  const canDispatch = hasPermission("shipments:dispatch") && sh.status === "prepared";
  const canCancel =
    hasPermission("shipments:cancel") &&
    (sh.status === "draft" || sh.status === "prepared");
  const canDeleteDraft =
    hasPermission("shipments:prepare") && sh.status === "draft";
  const canTrack =
    hasPermission("shipments:tracking") &&
    sh.status !== "draft" &&
    sh.status !== "cancelled";
  const canReturn =
    hasPermission("shipments:return") &&
    (sh.status === "delivered" ||
      sh.status === "delivery_failed" ||
      sh.status === "returned");
  const canRelease = hasPermission("shipments:release");

  const openReturnDialog = () => {
    const initialLines: typeof returnLines = [];
    for (const item of sh.items) {
      if (item.is_serialized && item.serials.length > 0) {
        for (const su of item.serials) {
          initialLines.push({
            item_id: item.item_id,
            serial_number: su.serial_number,
            quantity: "1",
            condition: "good_condition",
            include: false,
          });
        }
      } else {
        initialLines.push({
          item_id: item.item_id,
          quantity: formatNumber(item.quantity),
          condition: "good_condition",
          include: false,
        });
      }
    }
    setReturnLines(initialLines);
    setReturnReason("");
    setReturnOpen(true);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <Link
            to="/shipments"
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Back to Shipments
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-mono text-xl font-semibold tracking-tight">
              {sh.shipment_code}
            </h1>
            <Badge variant={shipmentStatusVariant(sh.status)} className="capitalize">
              {sh.status.replace(/_/g, " ")}
            </Badge>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => setLabelOpen(true)}>
            <Printer className="h-3.5 w-3.5" />
            Print Label
          </Button>
          <Button variant="outline" size="sm" onClick={() => setPackingSlipOpen(true)}>
            <FileText className="h-3.5 w-3.5" />
            Print Packing Slip
          </Button>
          {canConfirm && (
            <Button size="sm" onClick={() => setConfirmOpen(true)}>
              <CheckCircle2 className="h-3.5 w-3.5" />
              Confirm Shipment
            </Button>
          )}
          {hasPermission("sales:write") &&
            sh.status !== "draft" &&
            sh.status !== "cancelled" &&
            !sh.invoice_id && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => navigate(`/invoices?shipmentId=${sh.id}`)}
              >
                <FilePlus2 className="h-3.5 w-3.5" />
                Create Invoice
              </Button>
            )}
          {canDispatch && (
            <Button
              size="sm"
              onClick={() => {
                setCourier(sh.courier_name ?? "");
                setTrackingNum(sh.tracking_number ?? "");
                setLocationText(sh.current_location ?? "");
                setDescriptionText("");
                setDispatchOpen(true);
              }}
            >
              <Truck className="h-3.5 w-3.5" />
              Dispatch
            </Button>
          )}
          {canTrack && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setNextStatus(nextStatuses[0] ?? "in_transit");
                setLocationText(sh.current_location ?? "");
                setDescriptionText("");
                setTrackingOpen(true);
              }}
            >
              <MapPin className="h-3.5 w-3.5" />
              Update Tracking / Status
            </Button>
          )}
          {canReturn && (
            <Button variant="outline" size="sm" onClick={openReturnDialog}>
              <RotateCcw className="h-3.5 w-3.5" />
              Register Return
            </Button>
          )}
          {canCancel && (
            <Button variant="destructive" size="sm" onClick={() => setCancelOpen(true)}>
              <XCircle className="h-3.5 w-3.5" />
              Cancel Shipment
            </Button>
          )}
          {canDeleteDraft && (
            <Button
              variant="outline"
              size="sm"
              className="border-destructive text-destructive hover:bg-destructive/10"
              onClick={() => {
                setDeleteErr(null);
                setDeleteOpen(true);
              }}
            >
              <Trash2 className="h-3.5 w-3.5" />
              Delete Draft
            </Button>
          )}
        </div>
      </div>

      {releaseMut.isError && <Alert variant="destructive">{releaseMut.error.message}</Alert>}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle>Shipment Information</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1.5 text-sm">
            <div className="flex justify-between">
              <span className="text-muted-foreground">Created</span>
              <span>{new Date(sh.created_at).toLocaleString()}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Source Location</span>
              <span className="font-mono">{sh.source_location_code}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Dispatch Date</span>
              <span>{sh.shipment_date ?? "—"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Expected Delivery</span>
              <span>{sh.expected_delivery_date ?? "—"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Actual Delivery</span>
              <span>{sh.actual_delivery_date ?? "—"}</span>
            </div>
            <div className="flex justify-between border-t pt-1">
              <span className="text-muted-foreground">Total COGS</span>
              <span className="font-mono font-medium">
                {formatCurrency(sh.total_cogs, symbol)}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Declared Value</span>
              <span className="font-mono font-medium">
                {formatCurrency(sh.total_price, symbol)}
              </span>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Recipient Snapshot</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1 text-sm">
            <div className="font-medium">{sh.snap_recipient_name}</div>
            {sh.snap_company_name && (
              <div className="text-muted-foreground">{sh.snap_company_name}</div>
            )}
            <div>
              {sh.snap_address_line}, {sh.snap_city}
              {sh.snap_district_state ? `, ${sh.snap_district_state}` : ""}{" "}
              {sh.snap_postal_code ?? ""}, {sh.snap_country}
            </div>
            <div className="pt-1 text-xs text-muted-foreground">
              {[sh.snap_contact_person, sh.snap_phone, sh.snap_email]
                .filter(Boolean)
                .join(" • ") || "No contact details"}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Shipping &amp; Location</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1.5 text-sm">
            <div className="flex justify-between">
              <span className="text-muted-foreground">Courier</span>
              <span>{sh.courier_name ?? "Manual / Internal"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Tracking #</span>
              <span className="font-mono">{sh.tracking_number ?? "—"}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Origin</span>
              <span>{sh.origin_address}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Current Location</span>
              <span className="font-medium">{sh.current_location ?? "—"}</span>
            </div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Shipment Items</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Item</TableHead>
                <TableHead>Type</TableHead>
                <TableHead className="text-right">Qty</TableHead>
                <TableHead className="text-right">Unit Price</TableHead>
                <TableHead className="text-right">Line Total</TableHead>
                <TableHead>Serial Numbers &amp; Batches</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sh.items.map((item) => (
                <TableRow key={item.id}>
                  <TableCell>
                    <Link to={`/inventory/${item.item_id}`} className="font-medium hover:underline">
                      {item.item_name}
                    </Link>
                    <div className="font-mono text-xs text-muted-foreground">{item.item_sku}</div>
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline">{formatItemType(item.item_type)}</Badge>
                  </TableCell>
                  <TableCell className="text-right font-mono">
                    {formatNumber(item.quantity)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {formatCurrency(item.unit_price, symbol)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs font-medium">
                    {formatCurrency(item.line_total, symbol)}
                  </TableCell>
                  <TableCell>
                    {item.serials.length === 0 ? (
                      <span className="text-xs text-muted-foreground">Quantity-based</span>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {item.serials.map((s) => (
                          <Link key={s.serial_unit_id} to={serialDetailUrl(s.serial_number)}>
                            <Badge variant="outline" className="font-mono text-xs hover:bg-accent">
                              {s.serial_number} {s.batch_code ? `(${s.batch_code})` : ""}
                            </Badge>
                          </Link>
                        ))}
                      </div>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Shipment Timeline</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          {sh.tracking_events.map((ev) => (
            <div key={ev.id} className="flex items-start gap-3 border-l-2 border-primary/40 pl-3">
              <div className="min-w-0 flex-1 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={shipmentStatusVariant(ev.new_status)} className="capitalize">
                    {ev.new_status.replace(/_/g, " ")}
                  </Badge>
                  {ev.location && <span className="font-medium">{ev.location}</span>}
                  <span className="text-xs text-muted-foreground">
                    by {ev.updated_by_username} • {new Date(ev.created_at).toLocaleString()}
                  </span>
                </div>
                {ev.description && (
                  <p className="mt-1 text-xs text-muted-foreground">{ev.description}</p>
                )}
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      {sh.returns.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Returned Items &amp; Inspection Release</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            {sh.returns.map((ret) => (
              <div key={ret.id} className="rounded-md border p-3">
                <div className="mb-2 flex items-center justify-between text-sm">
                  <span className="font-mono font-semibold">{ret.return_code}</span>
                  <span className="text-xs text-muted-foreground">{ret.reason}</span>
                </div>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Item / Serial</TableHead>
                      <TableHead className="text-right">Qty</TableHead>
                      <TableHead>Condition</TableHead>
                      <TableHead>Disposition</TableHead>
                      {canRelease && <TableHead className="text-right">Inspection Action</TableHead>}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {ret.items.map((ri) => (
                      <TableRow key={ri.id}>
                        <TableCell>
                          <div className="font-medium">{ri.item_sku}</div>
                          {ri.serial_number && (
                            <div className="font-mono text-xs text-muted-foreground">
                              {ri.serial_number}
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {formatNumber(ri.quantity)}
                        </TableCell>
                        <TableCell className="capitalize">
                          {ri.condition.replace(/_/g, " ")}
                        </TableCell>
                        <TableCell>
                          <Badge variant="outline">
                            {ri.disposition_status.replace(/_/g, " ")}
                          </Badge>
                        </TableCell>
                        {canRelease && (
                          <TableCell className="text-right">
                            {ri.disposition_status === "pending_release" && (
                              <div className="inline-flex gap-1">
                                {(ri.condition === "good_condition" ||
                                  ri.condition === "needs_inspection") && (
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    onClick={() =>
                                      releaseMut.mutate({
                                        returnItemId: ri.id,
                                        action: "release_to_stock",
                                      })
                                    }
                                  >
                                    Release to Stock
                                  </Button>
                                )}
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() =>
                                    releaseMut.mutate({
                                      returnItemId: ri.id,
                                      action: "quarantine_defect",
                                    })
                                  }
                                >
                                  Quarantine
                                </Button>
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() =>
                                    releaseMut.mutate({
                                      returnItemId: ri.id,
                                      action: "scrap",
                                    })
                                  }
                                >
                                  Scrap
                                </Button>
                              </div>
                            )}
                          </TableCell>
                        )}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      <ShipmentLabelDialog
        open={labelOpen}
        onOpenChange={setLabelOpen}
        shipmentId={sh.id}
      />

      <ShipmentPackingSlipDialog
        open={packingSlipOpen}
        onOpenChange={setPackingSlipOpen}
        shipment={sh}
      />

      {/* Confirm Shipment Dialog */}
      <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Confirm Shipment {sh.shipment_code}</DialogTitle>
            <DialogDescription>
              This atomically deducts the selected units from available inventory and marks them prepared for dispatch.
            </DialogDescription>
          </DialogHeader>
          {confirmMut.isError && <Alert variant="destructive">{confirmMut.error.message}</Alert>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmOpen(false)}>
              Cancel
            </Button>
            <Button disabled={confirmMut.isPending} onClick={() => confirmMut.mutate()}>
              {confirmMut.isPending ? "Confirming..." : "Confirm & Deduct Inventory"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Dispatch Dialog */}
      <Dialog open={dispatchOpen} onOpenChange={setDispatchOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Dispatch Shipment {sh.shipment_code}</DialogTitle>
          </DialogHeader>
          {dispatchMut.isError && <Alert variant="destructive">{dispatchMut.error.message}</Alert>}
          <div className="space-y-3">
            <Input
              placeholder="Courier / Provider"
              value={courier}
              onChange={(e) => setCourier(e.target.value)}
            />
            <Input
              placeholder="Tracking Number"
              value={trackingNum}
              onChange={(e) => setTrackingNum(e.target.value)}
            />
            <Input
              placeholder="Dispatch Location"
              value={locationText}
              onChange={(e) => setLocationText(e.target.value)}
            />
            <Textarea
              placeholder="Dispatch notes..."
              value={descriptionText}
              onChange={(e) => setDescriptionText(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDispatchOpen(false)}>
              Cancel
            </Button>
            <Button disabled={dispatchMut.isPending} onClick={() => dispatchMut.mutate()}>
              Confirm Dispatch
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Tracking / Status Update Dialog */}
      <Dialog open={trackingOpen} onOpenChange={setTrackingOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Update Status or Location Checkpoint</DialogTitle>
          </DialogHeader>
          {(statusMut.isError || checkpointMut.isError) && (
            <Alert variant="destructive">
              {statusMut.error?.message || checkpointMut.error?.message}
            </Alert>
          )}
          <div className="space-y-3">
            {nextStatuses.length > 0 && (
              <div className="space-y-1">
                <Label>Advance Status (optional)</Label>
                <Select
                  value={nextStatus}
                  onChange={(e) => setNextStatus(e.target.value as ShipmentStatus)}
                >
                  {nextStatuses.map((s) => (
                    <option key={s} value={s}>
                      {s.replace(/_/g, " ")}
                    </option>
                  ))}
                </Select>
              </div>
            )}
            <div className="space-y-1">
              <Label>Current Location</Label>
              <Input
                placeholder="Enter current transit hub or location"
                value={locationText}
                onChange={(e) => setLocationText(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Description / Notes</Label>
              <Textarea
                placeholder="Transit checkpoint details..."
                value={descriptionText}
                onChange={(e) => setDescriptionText(e.target.value)}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setTrackingOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="outline"
              disabled={!locationText.trim() || !descriptionText.trim() || checkpointMut.isPending}
              onClick={() => checkpointMut.mutate()}
            >
              Add Location Note Only
            </Button>
            {nextStatuses.length > 0 && (
              <Button disabled={statusMut.isPending} onClick={() => statusMut.mutate()}>
                Update Status
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Cancel Shipment Dialog */}
      <Dialog open={cancelOpen} onOpenChange={setCancelOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Cancel Shipment {sh.shipment_code}</DialogTitle>
            <DialogDescription>
              If already Prepared, allocated inventory will be restored via a reversal ledger entry.
            </DialogDescription>
          </DialogHeader>
          {cancelMut.isError && <Alert variant="destructive">{cancelMut.error.message}</Alert>}
          <Textarea
            placeholder="Reason for cancellation (required)..."
            value={cancelReason}
            onChange={(e) => setCancelReason(e.target.value)}
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setCancelOpen(false)}>
              Keep Shipment
            </Button>
            <Button
              variant="destructive"
              disabled={cancelReason.trim().length < 3 || cancelMut.isPending}
              onClick={() => cancelMut.mutate()}
            >
              Confirm Cancellation
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Return Registration Dialog */}
      <Dialog open={returnOpen} onOpenChange={setReturnOpen}>
        <DialogContent className="max-w-xl">
          <DialogHeader>
            <DialogTitle>Register Returned Items — {sh.shipment_code}</DialogTitle>
            <DialogDescription>
              Returned items are quarantined pending authorized inspection release.
            </DialogDescription>
          </DialogHeader>
          {returnMut.isError && <Alert variant="destructive">{returnMut.error.message}</Alert>}
          <div className="space-y-3">
            <Textarea
              placeholder="Return reason (required)..."
              value={returnReason}
              onChange={(e) => setReturnReason(e.target.value)}
            />
            <div className="max-h-60 space-y-2 overflow-y-auto">
              {returnLines.map((rl, idx) => (
                <div key={idx} className="flex flex-wrap items-center gap-2 rounded border p-2 text-xs">
                  <input
                    type="checkbox"
                    checked={rl.include}
                    onChange={(e) =>
                      setReturnLines((prev) =>
                        prev.map((x, i) => (i === idx ? { ...x, include: e.target.checked } : x))
                      )
                    }
                  />
                  <span className="flex-1 font-mono">
                    {rl.serial_number ?? rl.item_id}
                  </span>
                  {!rl.serial_number && (
                    <Input
                      type="number"
                      min="1"
                      className="h-7 w-20"
                      value={rl.quantity}
                      onChange={(e) =>
                        setReturnLines((prev) =>
                          prev.map((x, i) => (i === idx ? { ...x, quantity: e.target.value } : x))
                        )
                      }
                    />
                  )}
                  <Select
                    className="h-7 w-40"
                    value={rl.condition}
                    onChange={(e) =>
                      setReturnLines((prev) =>
                        prev.map((x, i) =>
                          i === idx
                            ? { ...x, condition: e.target.value as ReturnCondition }
                            : x
                        )
                      )
                    }
                  >
                    <option value="good_condition">Good condition</option>
                    <option value="needs_inspection">Needs inspection</option>
                    <option value="damaged">Damaged</option>
                    <option value="defective">Defective</option>
                  </Select>
                </div>
              ))}
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setReturnOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                returnReason.trim().length < 3 ||
                returnLines.every((l) => !l.include) ||
                returnMut.isPending
              }
              onClick={() => returnMut.mutate()}
            >
              Submit Return
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={`Delete Draft — ${sh.shipment_code}`}
        description="Delete this draft shipment permanently? No stock has been reserved or deducted."
        error={deleteErr}
        isDeleting={deleteDraftMut.isPending}
        onConfirm={() => deleteDraftMut.mutate()}
      />
    </div>
  );
}
