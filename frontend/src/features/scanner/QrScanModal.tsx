import { QrCode, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { CameraScannerView } from "@/features/scanner/CameraScannerView";
import { apiRequest } from "@/lib/api";
import type { BarcodeResolveResponse } from "@/types/api";

interface QrScanModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onResolved: (rawCode: string, resolution: BarcodeResolveResponse) => void;
}

export function QrScanModal({ open, onOpenChange, onResolved }: QrScanModalProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [codeInput, setCodeInput] = useState("");
  const [cameraActive, setCameraActive] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [resolving, setResolving] = useState(false);

  useEffect(() => {
    if (open) {
      setCodeInput("");
      setError(null);
      setTimeout(() => inputRef.current?.focus(), 50);
    } else {
      setCameraActive(false);
    }
  }, [open]);

  const handleScan = async (rawValue: string) => {
    const clean = rawValue.trim();
    if (!clean) return;
    setError(null);
    setResolving(true);
    try {
      const res = await apiRequest<BarcodeResolveResponse>("/barcodes/resolve", {
        method: "POST",
        body: JSON.stringify({ code: clean }),
      });
      setCameraActive(false);
      onOpenChange(false);
      onResolved(clean, res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to inspect QR code");
    } finally {
      setResolving(false);
    }
  };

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
          {error && <Alert variant="destructive">{error}</Alert>}

          <div className="flex gap-2">
            <Input
              ref={inputRef}
              value={codeInput}
              disabled={resolving}
              onChange={(e) => setCodeInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  void handleScan(codeInput);
                }
              }}
              placeholder="Scan QR / barcode here (ends with Enter)..."
              className="font-mono"
            />
            <Button
              type="button"
              disabled={!codeInput.trim() || resolving}
              onClick={() => void handleScan(codeInput)}
            >
              <Search className="h-4 w-4" />
              {resolving ? "Checking..." : "Next"}
            </Button>
          </div>

          <CameraScannerView
            compact
            active={cameraActive}
            onActiveChange={setCameraActive}
            onDecode={(text) => {
              setCodeInput(text);
              void handleScan(text);
            }}
          />
        </div>
      </DialogContent>
    </Dialog>
  );
}
