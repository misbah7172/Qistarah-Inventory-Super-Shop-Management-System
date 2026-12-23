import { useQuery } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { useRef } from "react";

import { Code128Svg, QrCodeSvg } from "@/components/common/BarcodeGraphic";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { apiRequest } from "@/lib/api";
import { printElementInIframe } from "@/lib/printHtml";
import type { ShipmentLabelData } from "@/types/api";

interface ShipmentLabelDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  shipmentId: string;
}

export function ShipmentLabelDialog({
  open,
  onOpenChange,
  shipmentId,
}: ShipmentLabelDialogProps) {
  const sheetRef = useRef<HTMLDivElement | null>(null);
  const labelQuery = useQuery({
    queryKey: ["shipment-label", shipmentId],
    queryFn: () => apiRequest<ShipmentLabelData>(`/shipments/${shipmentId}/label`),
    enabled: open && Boolean(shipmentId),
  });

  const data = labelQuery.data;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] max-w-lg overflow-y-auto p-5">
        <DialogHeader>
          <DialogTitle>Print Shipment Label</DialogTitle>
          <DialogDescription>
            Browser print layout for shipping and thermal label printers (100×150 mm / 4×6 in).
          </DialogDescription>
        </DialogHeader>

        {data && (
          <div ref={sheetRef} className="flex justify-center">
            <div
              style={{ breakInside: "avoid", pageBreakInside: "avoid" }}
              className="box-border w-[100mm] min-h-[145mm] rounded border-2 border-black bg-white p-[4mm] text-black"
            >
              <div className="flex items-center justify-between border-b-2 border-black pb-2">
                <div>
                  <div className="text-xs font-bold uppercase tracking-wider">
                    {data.company_name}
                  </div>
                  <div className="font-mono text-sm font-bold">{data.shipment_code}</div>
                </div>
                <QrCodeSvg value={data.shipment_barcode} size={56} />
              </div>

              <div className="mt-3 space-y-1 border-b border-black/30 pb-3 text-xs">
                <div className="text-[10px] font-bold uppercase text-neutral-600">Deliver To</div>
                <div className="text-sm font-bold">{data.recipient_name}</div>
                {data.company_name_recipient && (
                  <div className="font-medium">{data.company_name_recipient}</div>
                )}
                <div>{data.delivery_address}</div>
                {data.contact_number && <div>Tel: {data.contact_number}</div>}
              </div>

              <div className="mt-2 flex justify-between text-xs">
                <div>
                  <span className="font-semibold">Courier: </span>
                  {data.courier_name ?? "Manual / Internal"}
                </div>
                {data.tracking_number && (
                  <div className="font-mono">Trk: {data.tracking_number}</div>
                )}
              </div>

              <div className="mt-3 flex justify-center border-t border-black/30 pt-2">
                <Code128Svg value={data.shipment_barcode} height={42} width={1.6} />
              </div>
            </div>
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Close
          </Button>
          <Button
            onClick={() =>
              printElementInIframe(sheetRef.current, {
                title: data ? `Shipment ${data.shipment_code}` : "Shipment Label",
                pageSizeCss: "auto",
                pageMarginMm: 5,
              })
            }
            disabled={!data}
          >
            <Printer className="h-4 w-4" />
            Print Label
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
