import { Printer } from "lucide-react";
import { useRef } from "react";

import { Code128Svg, QrCodeSvg } from "@/components/common/BarcodeGraphic";
import { formatCurrency } from "@/components/common/StockStatusBadge";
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
import { formatQuantity, typedPrice } from "@/lib/units";
import type { PurchaseOrderDetail } from "@/types/api";

interface PurchaseOrderPrintDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  po: PurchaseOrderDetail;
}

export function PurchaseOrderPrintDialog({
  open,
  onOpenChange,
  po,
}: PurchaseOrderPrintDialogProps) {
  const sheetRef = useRef<HTMLDivElement | null>(null);
  const { companyName, symbol } = useCurrency();

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-4xl overflow-y-auto p-5">
        <DialogHeader>
          <DialogTitle>Print Purchase Order — {po.po_number}</DialogTitle>
          <DialogDescription>
            A4 printable supplier Purchase Order (Print or Save as PDF).
          </DialogDescription>
        </DialogHeader>

        <div className="rounded-md border bg-neutral-100 p-4">
          <div ref={sheetRef}>
            <div className="w-full rounded border border-neutral-300 bg-white p-6 text-black">
              <div className="flex flex-wrap items-start justify-between gap-4 border-b-2 border-black pb-4">
                <div>
                  <div className="text-xs font-bold uppercase tracking-wider text-neutral-600">
                    {companyName}
                  </div>
                  <h2 className="mt-0.5 text-2xl font-bold tracking-tight">PURCHASE ORDER</h2>
                  <div className="mt-1 font-mono text-sm font-semibold">{po.po_number}</div>
                  <div className="text-xs capitalize text-neutral-600">
                    Status: {po.status.replace(/_/g, " ")}
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <Code128Svg value={po.po_number} height={38} width={1.4} />
                  <QrCodeSvg value={po.po_number} size={56} />
                </div>
              </div>

              <div className="mt-4 grid grid-cols-2 gap-6 text-xs">
                <div className="space-y-1 rounded border border-neutral-300 p-3">
                  <div className="text-[10px] font-bold uppercase tracking-wider text-neutral-500">
                    Supplier / Vendor
                  </div>
                  <div className="text-sm font-bold">{po.supplier_name}</div>
                  {po.supplier_ref && <div>Quote Ref: {po.supplier_ref}</div>}
                </div>
                <div className="space-y-1 rounded border border-neutral-300 p-3">
                  <div className="text-[10px] font-bold uppercase tracking-wider text-neutral-500">
                    Ship To (Warehouse)
                  </div>
                  <div className="font-semibold">{companyName}</div>
                  <div className="font-mono">Location: {po.destination_location_code}</div>
                  <div>
                    Order Date: {po.order_date ?? "Draft"} • Expected:{" "}
                    {po.expected_date ?? "TBD"}
                  </div>
                </div>
              </div>

              <table className="mt-4 w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b-2 border-black text-left">
                    <th className="py-2 pr-2">#</th>
                    <th className="py-2 pr-2">SKU</th>
                    <th className="py-2 pr-2">Description</th>
                    <th className="py-2 pr-2 text-right">Qty Ordered</th>
                    <th className="py-2 pr-2 text-right">Unit Cost</th>
                    <th className="py-2 text-right">Line Total</th>
                  </tr>
                </thead>
                <tbody>
                  {po.items.map((item, idx) => (
                    <tr key={item.id} className="border-b border-neutral-200">
                      <td className="py-2 pr-2 font-mono">{idx + 1}</td>
                      <td className="py-2 pr-2 font-mono font-semibold">{item.item_sku}</td>
                      <td className="py-2 pr-2">{item.item_name}</td>
                      <td className="py-2 pr-2 text-right font-mono">
                        {formatQuantity(
                          item.quantity_ordered,
                          item.unit_of_measure,
                          item.entry,
                          true
                        )}
                      </td>
                      <td className="py-2 pr-2 text-right font-mono">
                        {formatCurrency(typedPrice(item.unit_cost, item.entry), symbol)}
                      </td>
                      <td className="py-2 text-right font-mono font-semibold">
                        {formatCurrency(item.line_total, symbol)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="mt-4 flex flex-wrap items-start justify-between gap-4 border-t border-black pt-3 text-xs">
                <div className="max-w-md">{po.notes ? `Notes: ${po.notes}` : ""}</div>
                <div className="min-w-[200px] space-y-1 text-right">
                  <div className="flex justify-between gap-6 text-sm font-bold">
                    <span>Order Total:</span>
                    <span className="font-mono">{formatCurrency(po.total_cost, symbol)}</span>
                  </div>
                </div>
              </div>

              <div className="mt-10 grid grid-cols-2 gap-10 text-xs">
                <div className="border-t border-neutral-400 pt-1.5 text-neutral-600">
                  Authorized By (Name / Signature / Date)
                </div>
                <div className="border-t border-neutral-400 pt-1.5 text-neutral-600">
                  Vendor Confirmation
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
                title: `Purchase Order ${po.po_number}`,
                pageSizeCss: "A4",
                pageMarginMm: 10,
              })
            }
          >
            <Printer className="h-4 w-4" />
            Print PO
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
