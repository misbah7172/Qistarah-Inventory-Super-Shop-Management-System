import JsBarcode from "jsbarcode";
import QRCode from "qrcode";
import { useEffect, useMemo, useRef, useState } from "react";

import { detectSymbology } from "@/lib/scan";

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

/** jsbarcode names and quiet zones (left, right) in bar widths. */
const LINEAR: Record<string, { format: string; quiet: [number, number] }> = {
  EAN13: { format: "EAN13", quiet: [11, 7] },
  EAN8: { format: "EAN8", quiet: [7, 7] },
  UPCA: { format: "UPC", quiet: [9, 9] },
  ITF14: { format: "ITF14", quiet: [10, 10] },
  CODE128: { format: "CODE128", quiet: [10, 10] },
};
/** One dot of a 203 dpi label printer. Bars of whole dots print sharp. */
const DOT_MM = 0.125;
/** Thinner bars than this are hard to scan. */
const MIN_BAR_MM = 0.19;

export interface LinearBarcode {
  /** "1101..." */
  bars: string;
  quietLeft: number;
  /** Bar widths including the quiet zones. */
  total: number;
  barMm: number;
  tooDense: boolean;
}

/** Bars that fit in `maxWidthMm`, or null when the text cannot be a line barcode. */
export function layoutBarcode(value: string, maxWidthMm: number): LinearBarcode | null {
  const { format, quiet } = LINEAR[detectSymbology(value).symbology];
  try {
    const target: { encodings?: { data: string }[] } = {};
    JsBarcode(target, value, { format, flat: true, displayValue: false });
    const bars = (target.encodings ?? []).map((e) => e.data).join("");
    if (!bars) return null;
    const total = bars.length + quiet[0] + quiet[1];
    const fit = maxWidthMm / total;
    // Whole printer dots when they fit, at most the nominal retail size.
    const dots = Math.floor(Math.min(fit, 0.375) / DOT_MM) * DOT_MM;
    const barMm = dots >= MIN_BAR_MM ? dots : Math.min(fit, 0.375);
    return { bars, quietLeft: quiet[0], total, barMm, tooDense: barMm < MIN_BAR_MM };
  } catch {
    return null;
  }
}

/** EAN-13, EAN-8, UPC-A, ITF-14 or Code 128, whichever fits the code, sized in millimeters. */
export function BarcodeSvg({
  value,
  maxWidthMm,
  heightMm,
}: {
  value: string;
  maxWidthMm: number;
  heightMm: number;
}) {
  const layout = useMemo(() => layoutBarcode(value, maxWidthMm), [value, maxWidthMm]);
  if (!layout) return null;
  const path = [...layout.bars.matchAll(/1+/g)]
    .map((run) => {
      const width = run[0].length;
      return `M${layout.quietLeft + run.index} 0h${width}v1h-${width}z`;
    })
    .join("");
  return (
    <svg
      role="img"
      aria-label={`Barcode ${value}`}
      viewBox={`0 0 ${layout.total} 1`}
      preserveAspectRatio="none"
      shapeRendering="crispEdges"
      className="mx-auto block shrink-0"
      style={{ width: `${layout.total * layout.barMm}mm`, height: `${heightMm}mm` }}
    >
      <rect width={layout.total} height={1} fill="#ffffff" />
      <path d={path} fill="#000000" />
    </svg>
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
