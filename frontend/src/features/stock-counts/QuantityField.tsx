import { Minus, Plus } from "lucide-react";
import { useRef } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fromScaled, toScaled } from "@/lib/units";

/** Keys of a scanner come within a few milliseconds of each other; nobody types that fast. */
const SCANNER_GAP_MS = 50;
const SHORTEST_CODE = 4;

interface QuantityFieldProps {
  label: string;
  unit: string;
  value: string;
  onChange: (value: string) => void;
  onEnter: () => void;
  /** A code scanned while the cursor was in this field. */
  onScan: (code: string) => void;
}

/** Large quantity field with + and -. A scan never ends up as a quantity. */
export function QuantityField({ label, unit, value, onChange, onEnter, onScan }: QuantityFieldProps) {
  const burst = useRef({ before: "", text: "", last: 0 });
  const step = (by: bigint) => {
    const next = (toScaled(value || "0", 4) ?? 0n) + by * 10_000n;
    onChange(fromScaled(next > 0n ? next : 0n, 4));
  };
  return (
    <div className="flex items-center gap-2">
      <Button
        type="button"
        variant="outline"
        className="h-12 w-12 shrink-0 p-0"
        aria-label={`One ${unit} less`}
        onClick={() => step(-1n)}
      >
        <Minus className="h-5 w-5" />
      </Button>
      <Input
        aria-label={label}
        inputMode="decimal"
        autoComplete="off"
        className="h-12 min-w-0 text-center font-mono text-xl"
        placeholder="—"
        value={value}
        onFocus={(e) => e.currentTarget.select()}
        onChange={(e) => onChange(e.target.value.replace(",", "."))}
        onKeyDown={(e) => {
          const now = performance.now();
          const keys = burst.current;
          const isFast = now - keys.last <= SCANNER_GAP_MS;
          if (e.key === "Enter") {
            e.preventDefault();
            if (isFast && keys.text.length >= SHORTEST_CODE) {
              onChange(keys.before);
              onScan(keys.text);
            } else {
              onEnter();
            }
            burst.current = { before: "", text: "", last: 0 };
          } else if (e.key.length === 1) {
            burst.current = isFast
              ? { ...keys, text: keys.text + e.key, last: now }
              : { before: value, text: e.key, last: now };
          }
        }}
      />
      <Button
        type="button"
        variant="outline"
        className="h-12 w-12 shrink-0 p-0"
        aria-label={`One ${unit} more`}
        onClick={() => step(1n)}
      >
        <Plus className="h-5 w-5" />
      </Button>
      <span className="w-28 shrink-0 text-sm text-muted-foreground">{unit}</span>
    </div>
  );
}
