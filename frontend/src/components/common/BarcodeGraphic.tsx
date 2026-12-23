import JsBarcode from "jsbarcode";
import QRCode from "qrcode";
import { useEffect, useMemo, useRef, useState } from "react";

interface Code128Props {
  value: string;
  height?: number;
  width?: number;
  displayValue?: boolean;
}

export function Code128Svg({
  value,
  height = 36,
  width = 1.4,
  displayValue = true,
}: Code128Props) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [invalidCode128, setInvalidCode128] = useState(false);

  useEffect(() => {
    if (!svgRef.current || !value) {
      setInvalidCode128(false);
      return;
    }
    try {
      JsBarcode(svgRef.current, value, {
        format: "CODE128",
        displayValue,
        fontSize: 11,
        height,
        width,
        margin: 2,
      });
      setInvalidCode128(false);
    } catch {
      setInvalidCode128(true);
    }
  }, [value, height, width, displayValue]);

  return (
    <>
      <svg
        ref={svgRef}
        className={invalidCode128 ? "hidden" : "h-auto max-w-full"}
      />
      {invalidCode128 && (
        <div className="rounded border border-dashed border-black/30 px-2 py-1 font-mono text-[10px] text-neutral-700">
          {value}
        </div>
      )}
    </>
  );
}

export function QrCodeSvg({ value, size = 64 }: { value: string; size?: number }) {
  const vectorQr = useMemo(() => {
    if (!value) return null;
    try {
      const errorCorrectionLevel = value.length <= 60 ? "M" : "L";
      const qr = QRCode.create(value, { errorCorrectionLevel });
      const moduleCount = qr.modules.size;
      const margin = 3;
      const total = moduleCount + margin * 2;
      const commands: string[] = [];

      for (let row = 0; row < moduleCount; row += 1) {
        let col = 0;
        while (col < moduleCount) {
          if (qr.modules.get(row, col)) {
            const start = col;
            while (col < moduleCount && qr.modules.get(row, col)) {
              col += 1;
            }
            const runWidth = col - start;
            commands.push(`M${start + margin} ${row + margin}h${runWidth}v1h-${runWidth}z`);
          } else {
            col += 1;
          }
        }
      }

      return { total, path: commands.join("") };
    } catch {
      return null;
    }
  }, [value]);

  if (!vectorQr) return null;
  return (
    <svg
      role="img"
      aria-label={`QR code ${value}`}
      viewBox={`0 0 ${vectorQr.total} ${vectorQr.total}`}
      width={size}
      height={size}
      shapeRendering="crispEdges"
      className="block shrink-0 bg-white"
      style={{ width: size, height: size }}
    >
      <rect width={vectorQr.total} height={vectorQr.total} fill="#ffffff" />
      <path d={vectorQr.path} fill="#000000" />
    </svg>
  );
}
