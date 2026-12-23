import { Camera, CameraOff } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";

interface CameraScannerViewProps {
  active: boolean;
  onActiveChange: (active: boolean) => void;
  onDecode: (text: string) => void;
  compact?: boolean;
}

interface VideoDeviceOption {
  deviceId: string;
  label: string;
}

export function CameraScannerView({
  active,
  onActiveChange,
  onDecode,
  compact = false,
}: CameraScannerViewProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const controlsRef = useRef<{ stop: () => void } | null>(null);
  const onDecodeRef = useRef(onDecode);
  onDecodeRef.current = onDecode;

  const [cameraError, setCameraError] = useState<string | null>(null);
  const [devices, setDevices] = useState<VideoDeviceOption[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState("");

  const refreshDevices = useCallback(async () => {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {
      const list = await navigator.mediaDevices.enumerateDevices();
      const videoInputs = list
        .filter((d) => d.kind === "videoinput")
        .map((d, idx) => ({
          deviceId: d.deviceId,
          label: d.label || `Camera ${idx + 1}`,
        }));
      setDevices(videoInputs);
      if (videoInputs.length > 0 && !selectedDeviceId) {
        setSelectedDeviceId(videoInputs[0].deviceId);
      }
    } catch {
      // Ignore enumeration errors before permissions are granted
    }
  }, [selectedDeviceId]);

  const stopCamera = useCallback(() => {
    controlsRef.current?.stop();
    controlsRef.current = null;
    onActiveChange(false);
  }, [onActiveChange]);

  const startCamera = useCallback(
    async (deviceIdOverride?: string) => {
      setCameraError(null);
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        setCameraError(
          "Camera scanning requires a browser with mediaDevices support (HTTPS or localhost)."
        );
        return;
      }
      controlsRef.current?.stop();
      controlsRef.current = null;
      onActiveChange(true);

      try {
        const { BrowserMultiFormatReader } = await import("@zxing/browser");
        const reader = new BrowserMultiFormatReader();
        if (!videoRef.current) return;
        const targetDeviceId = (deviceIdOverride ?? selectedDeviceId) || undefined;
        const onScanFrame: Parameters<typeof reader.decodeFromVideoDevice>[2] = (
          decoded,
          _err,
          ctrl
        ) => {
          if (decoded) {
            const text = decoded.getText();
            ctrl.stop();
            controlsRef.current = null;
            onActiveChange(false);
            onDecodeRef.current(text);
          }
        };

        const hdConstraints: MediaStreamConstraints = {
          video: {
            ...(targetDeviceId
              ? { deviceId: { exact: targetDeviceId } }
              : { facingMode: { ideal: "environment" } }),
            width: { ideal: 1280 },
            height: { ideal: 720 },
          },
        };

        let controls;
        try {
          controls = await reader.decodeFromConstraints(
            hdConstraints,
            videoRef.current,
            onScanFrame
          );
        } catch {
          controls = await reader.decodeFromVideoDevice(
            targetDeviceId,
            videoRef.current,
            onScanFrame
          );
        }
        controlsRef.current = controls;
        void refreshDevices();
      } catch (err) {
        onActiveChange(false);
        setCameraError(
          err instanceof Error
            ? `Camera unavailable: ${err.message}`
            : "Camera access denied or unavailable."
        );
      }
    },
    [onActiveChange, refreshDevices, selectedDeviceId]
  );

  useEffect(() => {
    void refreshDevices();
    return () => {
      controlsRef.current?.stop();
      controlsRef.current = null;
    };
  }, [refreshDevices]);

  useEffect(() => {
    if (!active && controlsRef.current) {
      controlsRef.current.stop();
      controlsRef.current = null;
    }
  }, [active]);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        {!active ? (
          <Button type="button" variant="outline" onClick={() => void startCamera()}>
            <Camera className="h-4 w-4" />
            Start Camera Scan
          </Button>
        ) : (
          <Button type="button" variant="destructive" onClick={stopCamera}>
            <CameraOff className="h-4 w-4" />
            Stop Camera
          </Button>
        )}

        {devices.length > 1 && (
          <Select
            className={compact ? "max-w-[220px]" : "max-w-xs"}
            value={selectedDeviceId}
            onChange={(e) => {
              const nextId = e.target.value;
              setSelectedDeviceId(nextId);
              if (active) {
                void startCamera(nextId);
              }
            }}
          >
            {devices.map((cam) => (
              <option key={cam.deviceId} value={cam.deviceId}>
                {cam.label}
              </option>
            ))}
          </Select>
        )}
      </div>

      {cameraError && <Alert variant="warning">{cameraError}</Alert>}

      <div
        className={
          active ? "max-w-md overflow-hidden rounded-md border bg-black" : "hidden"
        }
      >
        <video ref={videoRef} className="w-full" />
      </div>
    </div>
  );
}
