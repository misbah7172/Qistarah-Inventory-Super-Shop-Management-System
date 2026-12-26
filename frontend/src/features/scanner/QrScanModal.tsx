import { QrCode } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { CameraScannerView } from "@/features/scanner/CameraScannerView";
import { useScan } from "@/lib/scan";
import type { BarcodeResolveResponse } from "@/types/api";

interface QrScanModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onResolved: (rawCode: string, resolution: BarcodeResolveResponse) => void;
}

export function QrScanModal({ open, onOpenChange, onResolved }: QrScanModalProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [cameraActive, setCameraActive] = useState(false);

  const scan = useScan({
    onScan: (res, code) => {
      // A scale label that cannot be read is not a new item: say why and stay open.
      if (res.status === "invalid") {
        return { kind: "destructive", text: res.message ?? `${code} cannot be used` };
      }
      setCameraActive(false);
      onOpenChange(false);
      onResolved(code, res);
    },
  });
  const { reset } = scan;

  useEffect(() => {
    if (open) {
      reset();
      setTimeout(() => inputRef.current?.focus(), 50);
    } else {
      setCameraActive(false);
    }
  }, [open, reset]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <QrCode className="h-4 w-4" />
            Scan Item QR Code
          </DialogTitle>
          <DialogDescription>
            Scan using a USB/Bluetooth scanner in the input box below, or start your webcam/phone camera. An editable item popup will open immediately with the scanned details.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <ScanNotice scan={scan} />
          <ScanBox
            scan={scan}
            inputRef={inputRef}
            label="Scan a QR code or barcode"
            buttonText="Next"
          />

          <CameraScannerView
            compact
            active={cameraActive}
            onActiveChange={setCameraActive}
            onDecode={scan.submit}
          />
        </div>
      </DialogContent>
    </Dialog>
  );
}
