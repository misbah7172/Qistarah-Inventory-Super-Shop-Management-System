import { Printer } from "lucide-react";
import { useRef, useState } from "react";

import { Code128Svg, QrCodeSvg } from "@/components/common/BarcodeGraphic";
import { formatCurrency, formatItemType, formatNumber } from "@/components/common/StockStatusBadge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useCurrency } from "@/lib/currency";
import { printElementInIframe } from "@/lib/printHtml";
import type { ShipmentDetail } from "@/types/api";

interface ShipmentPackingSlipDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  shipment: ShipmentDetail;
}

export function ShipmentPackingSlipDialog({
  open,
  onOpenChange,
  shipment,
}: ShipmentPackingSlipDialogProps) {
  const sheetRef = useRef<HTMLDivElement | null>(null);
  const [includePrices, setIncludePrices] = useState(
    Boolean(shipment.total_price && Number(shipment.total_price) > 0)
  );
  const { companyName, symbol } = useCurrency();

  const fullAddress = [
    shipment.snap_address_line,
    shipment.snap_city,
    shipment.snap_district_state,
    shipment.snap_postal_code,
    shipment.snap_country,
  ]
    .filter(Boolean)
    .join(", ");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-4xl overflow-y-auto p-5">
        <DialogHeader>
          <DialogTitle>Print Packing Slip — {shipment.shipment_code}</DialogTitle>
          <DialogDescription>
            A4 warehouse packing slip / delivery note with serial numbers and optional line values.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/40 px-3 py-2 text-sm">
          <label className="flex cursor-pointer items-center gap-2 font-medium">
            <input
              type="checkbox"
              className="h-4 w-4 rounded border-input"
              checked={includePrices}
              onChange={(e) => setIncludePrices(e.target.checked)}
            />
            Show Unit Prices &amp; Total Value (Valued Delivery Note)
          </label>
          <span className="text-xs text-muted-foreground">
            Paper size: A4 (Print or Save as PDF)
          </span>
        </div>

        <div className="rounded-md border bg-neutral-100 p-4">
          <div ref={sheetRef}>
            <div className="w-full rounded border border-neutral-300 bg-white p-6 text-black">
              {/* Header */}
              <div className="flex flex-wrap items-start justify-between gap-4 border-b-2 border-black pb-4">
                <div>
                  <div className="text-xs font-bold uppercase tracking-wider text-neutral-600">
                    {companyName}
                  </div>
                  <h2 className="mt-0.5 text-2xl font-bold tracking-tight">PACKING SLIP</h2>
                  <div className="mt-1 font-mono text-sm font-semibold">
                    {shipment.shipment_code}
                  </div>
                  <div className="text-xs capitalize text-neutral-600">
                    Status: {shipment.status.replace(/_/g, " ")}
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <Code128Svg value={shipment.shipment_code} height={38} width={1.4} />
                  <QrCodeSvg value={shipment.shipment_code} size={56} />
                </div>
              </div>

              {/* Addresses */}
              <div className="mt-4 grid grid-cols-2 gap-6 text-xs">
                <div className="space-y-1 rounded border border-neutral-300 p-3">
                  <div className="text-[10px] font-bold uppercase tracking-wider text-neutral-500">
                    Ship From
                  </div>
                  <div className="font-semibold">{companyName}</div>
                  <div>{shipment.origin_address}</div>
                  <div className="font-mono text-neutral-600">
                    Source Location: {shipment.source_location_code}
                  </div>
                </div>
                <div className="space-y-1 rounded border border-neutral-300 p-3">
                  <div className="text-[10px] font-bold uppercase tracking-wider text-neutral-500">
                    Deliver To
                  </div>
                  <div className="text-sm font-bold">{shipment.snap_recipient_name}</div>
                  {shipment.snap_company_name && (
                    <div className="font-medium">{shipment.snap_company_name}</div>
                  )}
                  <div>{fullAddress}</div>
                  {(shipment.snap_contact_person || shipment.snap_phone || shipment.snap_email) && (
                    <div className="pt-1 text-neutral-700">
                      {[shipment.snap_contact_person, shipment.snap_phone, shipment.snap_email]
                        .filter(Boolean)
                        .join(" • ")}
                    </div>
                  )}
                </div>
              </div>

              {/* Logistics metadata */}
              <div className="mt-4 grid grid-cols-4 gap-3 rounded border border-neutral-300 bg-neutral-50 p-2.5 text-xs">
                <div>
                  <div className="text-[10px] font-semibold uppercase text-neutral-500">
                    Dispatch Date
                  </div>
                  <div className="font-medium">{shipment.shipment_date ?? "—"}</div>
                </div>
                <div>
                  <div className="text-[10px] font-semibold uppercase text-neutral-500">
                    Expected Delivery
                  </div>
                  <div className="font-medium">{shipment.expected_delivery_date ?? "—"}</div>
                </div>
                <div>
                  <div className="text-[10px] font-semibold uppercase text-neutral-500">
                    Courier
                  </div>
                  <div className="font-medium">{shipment.courier_name ?? "Manual / Internal"}</div>
                </div>
                <div>
                  <div className="text-[10px] font-semibold uppercase text-neutral-500">
                    Tracking #
                  </div>
                  <div className="font-mono font-medium">{shipment.tracking_number ?? "—"}</div>
                </div>
              </div>

              {/* Items table */}
              <table className="mt-4 w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b-2 border-black text-left">
                    <th className="py-2 pr-2">#</th>
                    <th className="py-2 pr-2">SKU</th>
                    <th className="py-2 pr-2">Item &amp; Serial Numbers</th>
                    <th className="py-2 pr-2 text-right">Qty</th>
                    {includePrices && (
                      <>
                        <th className="py-2 pr-2 text-right">Unit Price</th>
                        <th className="py-2 text-right">Amount</th>
                      </>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {shipment.items.map((item, idx) => (
                    <tr key={item.id} className="border-b border-neutral-200 align-top">
                      <td className="py-2 pr-2 font-mono">{idx + 1}</td>
                      <td className="py-2 pr-2 font-mono font-semibold">{item.item_sku}</td>
                      <td className="py-2 pr-2">
                        <div className="font-medium">
                          {item.item_name}{" "}
                          <span className="text-[10px] text-neutral-500">
                            ({formatItemType(item.item_type)})
                          </span>
                        </div>
                        {item.serials.length > 0 && (
                          <div className="mt-1 font-mono text-[11px] text-neutral-700">
                            Serials: {item.serials.map((s) => s.serial_number).join(", ")}
                          </div>
                        )}
                        {item.notes && (
                          <div className="mt-0.5 text-[11px] italic text-neutral-600">
                            Note: {item.notes}
                          </div>
                        )}
                      </td>
                      <td className="py-2 pr-2 text-right font-mono font-semibold">
                        {formatNumber(item.quantity)} {item.unit_of_measure}
                      </td>
                      {includePrices && (
                        <>
                          <td className="py-2 pr-2 text-right font-mono">
                            {formatCurrency(item.unit_price, symbol)}
                          </td>
                          <td className="py-2 text-right font-mono font-semibold">
                            {formatCurrency(item.line_total, symbol)}
                          </td>
                        </>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>

              {/* Totals */}
              <div className="mt-4 flex flex-wrap items-start justify-between gap-4 border-t border-black pt-3 text-xs">
                <div className="max-w-md space-y-1">
                  {shipment.notes && (
                    <div>
                      <span className="font-semibold">Notes: </span>
                      {shipment.notes}
                    </div>
                  )}
                </div>
                <div className="min-w-[200px] space-y-1 text-right">
                  <div className="flex justify-between gap-6">
                    <span className="font-medium text-neutral-600">Total Quantity:</span>
                    <span className="font-mono font-bold">
                      {formatNumber(shipment.total_quantity)}
                    </span>
                  </div>
                  {includePrices && (
                    <div className="flex justify-between gap-6 border-t border-neutral-300 pt-1 text-sm font-bold">
                      <span>Total Declared Value:</span>
                      <span className="font-mono">
                        {formatCurrency(shipment.total_price, symbol)}
                      </span>
                    </div>
                  )}
                </div>
              </div>

              {/* Signatures */}
              <div className="mt-10 grid grid-cols-2 gap-10 text-xs">
                <div className="border-t border-neutral-400 pt-1.5 text-neutral-600">
                  Packed &amp; Verified By (Name / Signature / Date)
                </div>
                <div className="border-t border-neutral-400 pt-1.5 text-neutral-600">
                  Received In Good Condition By (Name / Signature / Date)
                </div>
              </div>
            </div>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Close
          </Button>
          <Button
            onClick={() =>
              printElementInIframe(sheetRef.current, {
                title: `Packing Slip ${shipment.shipment_code}`,
                pageSizeCss: "A4",
                pageMarginMm: 10,
              })
            }
          >
            <Printer className="h-4 w-4" />
            Print Packing Slip
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
