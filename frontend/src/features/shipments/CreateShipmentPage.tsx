import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Plus, QrCode, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import {
  AddressSelectField,
  LocationSelectField,
  RecipientSelectField,
} from "@/components/common/QuickAddSelects";
import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import { formatItemType, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, apiRequest } from "@/lib/api";
import { trimDecimal } from "@/lib/prices";
import { addScan, useScan, type ScanMessage } from "@/lib/scan";
import type {
  ItemWithStock,
  Location,
  PaginatedResponse,
  Recipient,
  SerialUnit,
  ShipmentDetail,
  ShipmentScanResolveResponse,
} from "@/types/api";

interface DraftLine {
  item_id: string;
  item_sku: string;
  item_name: string;
  is_serialized: boolean;
  quantity: string;
  unit_price: string;
  serial_numbers: string[];
}

const resolveForShipment = (code: string) =>
  apiRequest<ShipmentScanResolveResponse>("/shipments/scan", {
    method: "POST",
    body: JSON.stringify({ code }),
  });

export function CreateShipmentPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [useCustomAddress, setUseCustomAddress] = useState(false);
  const [recipientId, setRecipientId] = useState("");
  const [addressId, setAddressId] = useState("");
  const [customRecipient, setCustomRecipient] = useState({
    recipient_name: "",
    company_name: "",
    contact_person: "",
    phone: "",
    email: "",
    address_line: "",
    city: "",
    district_state: "",
    postal_code: "",
    country: "",
  });

  const [sourceLocationId, setSourceLocationId] = useState("");
  const [originAddress, setOriginAddress] = useState("Qistarah Warehouse");
  const [courierName, setCourierName] = useState("");
  const [trackingNumber, setTrackingNumber] = useState("");
  const [shipmentDate, setShipmentDate] = useState("");
  const [expectedDate, setExpectedDate] = useState("");
  const [notes, setNotes] = useState("");


  const [lines, setLines] = useState<DraftLine[]>([]);
  const [manualItemId, setManualItemId] = useState("");

  const recipientsQuery = useQuery({
    queryKey: ["recipients"],
    queryFn: () => apiRequest<Recipient[]>("/recipients"),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });

  const shippableItemsQuery = useQuery({
    queryKey: ["items", "shippable"],
    queryFn: async () => {
      const [cm, fd, svc] = await Promise.all([
        apiRequest<PaginatedResponse<ItemWithStock>>(
          "/items?item_type=custom_module&page=1&page_size=200"
        ),
        apiRequest<PaginatedResponse<ItemWithStock>>(
          "/items?item_type=finished_device&page=1&page_size=200"
        ),
        apiRequest<PaginatedResponse<ItemWithStock>>(
          "/items?item_type=service&page=1&page_size=200"
        ),
      ]);
      return [...cm.items, ...fd.items, ...svc.items];
    },
  });

  const inStockSerialsQuery = useQuery({
    queryKey: ["serials", "in_stock"],
    queryFn: () => apiRequest<SerialUnit[]>("/serials?status_filter=in_stock"),
  });

  const selectedRecipient = (recipientsQuery.data ?? []).find((r) => r.id === recipientId);
  const availableSerialsByItem = new Map<string, SerialUnit[]>();
  for (const su of inStockSerialsQuery.data ?? []) {
    const list = availableSerialsByItem.get(su.item_id) ?? [];
    list.push(su);
    availableSerialsByItem.set(su.item_id, list);
  }

  const onScan = (res: ShipmentScanResolveResponse): ScanMessage => {
    if (!res.eligible_for_shipment || !res.item_id) {
      return { kind: "destructive", text: res.message };
    }
    if (res.scan_kind === "serial_unit" && res.serial_number) {
      const sn = res.serial_number;
      if (lines.some((l) => l.serial_numbers.includes(sn))) {
        return { kind: "destructive", text: `Serial ${sn} is already in the shipment list.` };
      }
      const itemId = res.item_id;
      setLines((prev) => {
        const idx = prev.findIndex((l) => l.item_id === itemId);
        if (idx >= 0) {
          return prev.map((l, i) =>
            i === idx
              ? {
                  ...l,
                  serial_numbers: [...l.serial_numbers, sn],
                  quantity: String(l.serial_numbers.length + 1),
                }
              : l
          );
        }
        const matched = (shippableItemsQuery.data ?? []).find((i) => i.id === itemId);
        return [
          ...prev,
          {
            item_id: itemId,
            item_sku: res.item_sku ?? "",
            item_name: res.item_name ?? "",
            is_serialized: true,
            quantity: "1",
            unit_price: matched?.selling_price ?? "",
            serial_numbers: [sn],
          },
        ];
      });
      return { kind: "success", text: `Added ${sn} (${res.item_sku})` };
    }
    if (res.scan_kind !== "item") return { kind: "destructive", text: res.message };

    // Shipment lines are in base units: a carton scan adds its 12 pieces.
    const quantity = trimDecimal(res.quantity ?? "1");
    const line = lines.find((l) => l.item_id === res.item_id);
    if (res.is_serialized || !line) {
      const itemId = res.item_id;
      const isSerialized = Boolean(res.is_serialized);
      const listed = (shippableItemsQuery.data ?? []).find((i) => i.id === itemId);
      setLines((prev) =>
        prev.some((l) => l.item_id === itemId)
          ? prev
          : [
              ...prev,
              {
                item_id: itemId,
                item_sku: res.item_sku ?? "",
                item_name: res.item_name ?? "",
                is_serialized: isSerialized,
                quantity: isSerialized ? "0" : quantity,
                unit_price: listed?.selling_price ?? "",
                serial_numbers: [],
              },
            ]
      );
      return {
        kind: "success",
        text: res.is_serialized
          ? `Added ${res.item_sku}, now choose its serial numbers`
          : `Added ${quantity} x ${res.item_sku}`,
      };
    }
    const sum = addScan({ quantity: line.quantity, unit: null }, { quantity, unit: null }, true);
    if (!sum) return { kind: "destructive", text: `Check the quantity of ${res.item_sku} first` };
    setLines((prev) =>
      prev.map((l) => (l.item_id === line.item_id ? { ...l, quantity: sum.quantity } : l))
    );
    return {
      kind: "success",
      text: `Added ${quantity} x ${res.item_sku}, ${sum.quantity} in the list`,
    };
  };
  const scan = useScan<ShipmentScanResolveResponse>({
    resolve: resolveForShipment,
    onScan,
    isSaving: () => createMut.isPending,
  });

  const addManualItem = (itemId: string) => {
    const item = (shippableItemsQuery.data ?? []).find((i) => i.id === itemId);
    if (!item) return;
    setLines((prev) => {
      if (prev.some((l) => l.item_id === item.id)) return prev;
      return [
        ...prev,
        {
          item_id: item.id,
          item_sku: item.sku,
          item_name: item.name,
          is_serialized: item.is_serialized,
          quantity: item.is_serialized ? "0" : "1",
          unit_price: item.selling_price ?? "",
          serial_numbers: [],
        },
      ];
    });
    setManualItemId("");
  };

  const toggleLineSerial = (itemId: string, serialNumber: string) => {
    setLines((prev) =>
      prev.map((l) => {
        if (l.item_id !== itemId) return l;
        const exists = l.serial_numbers.includes(serialNumber);
        const nextSerials = exists
          ? l.serial_numbers.filter((s) => s !== serialNumber)
          : [...l.serial_numbers, serialNumber];
        return {
          ...l,
          serial_numbers: nextSerials,
          quantity: String(nextSerials.length),
        };
      })
    );
  };

  const createMut = useMutation<ShipmentDetail, ApiError>({
    mutationFn: () =>
      apiRequest<ShipmentDetail>("/shipments", {
        method: "POST",
        body: JSON.stringify({
          recipient_id: recipientId || null,
          address_id: !useCustomAddress && addressId ? addressId : null,
          custom_recipient: useCustomAddress ? customRecipient : null,
          source_location_id: sourceLocationId || null,
          origin_address: originAddress.trim() || "Qistarah Warehouse",
          courier_name: courierName.trim() || null,
          tracking_number: trackingNumber.trim() || null,
          shipment_date: shipmentDate || null,
          expected_delivery_date: expectedDate || null,
          notes: notes.trim() || null,
          items: lines.map((l) => ({
            item_id: l.item_id,
            quantity: l.quantity,
            unit_price: l.unit_price.trim() ? l.unit_price.trim() : null,
            serial_numbers: l.serial_numbers,
          })),
        }),
      }),
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ["shipments"] });
      navigate(`/shipments/${created.id}`);
    },
  });

  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/shipments"
          className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Shipments
        </Link>
        <h1 className="mt-1 text-xl font-semibold tracking-tight">Prepare New Shipment</h1>
      </div>

      {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Recipient &amp; Delivery Address</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={useCustomAddress}
                onChange={(e) => setUseCustomAddress(e.target.checked)}
              />
              Enter one-off / new delivery address instead of saved address
            </label>

            {!useCustomAddress ? (
              <div className="space-y-3">
                <div className="space-y-1">
                  <Label>Saved Recipient</Label>
                  <RecipientSelectField
                    value={recipientId}
                    onChange={(rid) => {
                      setRecipientId(rid);
                      const rec = (recipientsQuery.data ?? []).find((r) => r.id === rid);
                      const def = rec?.addresses.find((a) => a.is_default) ?? rec?.addresses[0];
                      setAddressId(def?.id ?? "");
                    }}
                    recipients={recipientsQuery.data ?? []}
                    defaultType="customer"
                    allowTypeSelection
                    withAddressOption
                    emptyLabel="Select recipient..."
                    addLabel="+ Add new recipient..."
                    onCreated={(created) => {
                      const def =
                        created.addresses.find((a) => a.is_default) ?? created.addresses[0];
                      setAddressId(def?.id ?? "");
                    }}
                  />
                </div>

                {selectedRecipient && (
                  <div className="space-y-1">
                    <Label>Saved Delivery Address</Label>
                    <AddressSelectField
                      recipientId={selectedRecipient.id}
                      value={addressId}
                      onChange={setAddressId}
                      addresses={selectedRecipient.addresses}
                    />
                  </div>
                )}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Input
                  placeholder="Recipient Name *"
                  value={customRecipient.recipient_name}
                  onChange={(e) =>
                    setCustomRecipient((p) => ({ ...p, recipient_name: e.target.value }))
                  }
                />
                <Input
                  placeholder="Company Name"
                  value={customRecipient.company_name}
                  onChange={(e) =>
                    setCustomRecipient((p) => ({ ...p, company_name: e.target.value }))
                  }
                />
                <Input
                  placeholder="Phone"
                  value={customRecipient.phone}
                  onChange={(e) => setCustomRecipient((p) => ({ ...p, phone: e.target.value }))}
                />
                <Input
                  placeholder="Email"
                  value={customRecipient.email}
                  onChange={(e) => setCustomRecipient((p) => ({ ...p, email: e.target.value }))}
                />
                <Input
                  className="sm:col-span-2"
                  placeholder="Full Street Address *"
                  value={customRecipient.address_line}
                  onChange={(e) =>
                    setCustomRecipient((p) => ({ ...p, address_line: e.target.value }))
                  }
                />
                <Input
                  placeholder="City *"
                  value={customRecipient.city}
                  onChange={(e) => setCustomRecipient((p) => ({ ...p, city: e.target.value }))}
                />
                <Input
                  placeholder="Country *"
                  value={customRecipient.country}
                  onChange={(e) => setCustomRecipient((p) => ({ ...p, country: e.target.value }))}
                />
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Logistics &amp; Dates</CardTitle>
          </CardHeader>
          <CardContent className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label>Source Location</Label>
              <LocationSelectField
                value={sourceLocationId}
                onChange={setSourceLocationId}
                locations={locationsQuery.data ?? []}
                emptyLabel="Default (MAIN)"
              />
            </div>
            <div className="space-y-1">
              <Label>Origin Address</Label>
              <Input
                value={originAddress}
                onChange={(e) => setOriginAddress(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Courier / Provider</Label>
              <Input
                placeholder="Enter courier or delivery method"
                value={courierName}
                onChange={(e) => setCourierName(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Tracking Number</Label>
              <Input
                placeholder="Optional tracking #"
                value={trackingNumber}
                onChange={(e) => setTrackingNumber(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Shipment Date</Label>
              <Input
                type="date"
                value={shipmentDate}
                onChange={(e) => setShipmentDate(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Expected Delivery</Label>
              <Input
                type="date"
                value={expectedDate}
                onChange={(e) => setExpectedDate(e.target.value)}
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label>Shipment Notes</Label>
              <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} />
            </div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <QrCode className="h-4 w-4" />
            Scan or Select Items to Ship
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <ScanBox scan={scan} label="Scan a barcode or serial number" />

            <div className="flex flex-1 gap-2">
              <Select
                className="max-w-md"
                value={manualItemId}
                onChange={(e) => setManualItemId(e.target.value)}
              >
                <option value="">Or select machine, module, or service manually...</option>
                {(shippableItemsQuery.data ?? []).map((it) => (
                  <option key={it.id} value={it.id}>
                    [{formatItemType(it.item_type)}] {it.sku} — {it.name} (
                    {it.item_type === "service"
                      ? `Non-stock / ${it.unit_of_measure}`
                      : `Avail: ${formatNumber(it.total_available)}`}
                    )
                  </option>
                ))}
              </Select>
              <Button
                type="button"
                variant="outline"
                disabled={!manualItemId}
                onClick={() => addManualItem(manualItemId)}
              >
                <Plus className="h-4 w-4" />
                Add Item
              </Button>
            </div>
          </div>

          <ScanNotice scan={scan} />

          {lines.map((line) => {
            const availSerials = availableSerialsByItem.get(line.item_id) ?? [];
            return (
              <div key={line.item_id} className="rounded-md border p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-mono text-xs font-semibold">{line.item_sku}</span> —{" "}
                    <span className="font-medium">{line.item_name}</span>
                  </div>
                  <div className="flex items-center gap-2">
                    {!line.is_serialized ? (
                      <Input
                        type="number"
                        min="0.0001"
                        step="any"
                        className="w-24"
                        value={line.quantity}
                        onChange={(e) =>
                          setLines((prev) =>
                            prev.map((l) =>
                              l.item_id === line.item_id
                                ? { ...l, quantity: e.target.value }
                                : l
                            )
                          )
                        }
                      />
                    ) : (
                      <Badge variant="outline" className="font-mono">
                        Selected Serials: {line.serial_numbers.length}
                      </Badge>
                    )}
                    <Input
                      type="number"
                      min="0"
                      step="any"
                      className="w-28"
                      placeholder="Unit price"
                      title="Optional unit selling/declared price"
                      value={line.unit_price}
                      onChange={(e) =>
                        setLines((prev) =>
                          prev.map((l) =>
                            l.item_id === line.item_id
                              ? { ...l, unit_price: e.target.value }
                              : l
                          )
                        )
                      }
                    />
                    <Button
                      variant="ghost"
                      size="icon"
                      onClick={() =>
                        setLines((prev) => prev.filter((l) => l.item_id !== line.item_id))
                      }
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                </div>

                {line.is_serialized && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {availSerials.map((su) => {
                      const picked = line.serial_numbers.includes(su.serial_number);
                      return (
                        <button
                          key={su.id}
                          type="button"
                          onClick={() => toggleLineSerial(line.item_id, su.serial_number)}
                          className={`rounded border px-2 py-0.5 font-mono text-xs ${
                            picked
                              ? "border-primary bg-primary text-primary-foreground"
                              : "border-border bg-card hover:bg-accent"
                          }`}
                        >
                          {su.serial_number}
                        </button>
                      );
                    })}
                    {availSerials.length === 0 && (
                      <span className="text-xs text-muted-foreground">
                        No in-stock serial units available.
                      </span>
                    )}
                  </div>
                )}
              </div>
            );
          })}

          <div className="flex justify-end">
            <Button
              disabled={lines.length === 0 || scan.busy || createMut.isPending}
              onClick={() => createMut.mutate()}
            >
              {createMut.isPending ? "Creating Draft..." : "Create Draft Shipment"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
