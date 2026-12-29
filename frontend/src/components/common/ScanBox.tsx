import { ScanLine, X } from "lucide-react";
import type { Ref } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { Scan } from "@/lib/scan";

interface ScanBoxProps {
  scan: Scan;
  /** For screen readers; also the placeholder when that is left out. */
  label: string;
  placeholder?: string;
  buttonText?: string;
  autoFocus?: boolean;
  inputRef?: Ref<HTMLInputElement>;
}

/** Input of `useScan`. Enter (the scanner sends it) never submits the form around it. */
export function ScanBox({
  scan,
  label,
  placeholder,
  buttonText = "Add",
  autoFocus,
  inputRef,
}: ScanBoxProps) {
  return (
    <div className="flex min-w-[230px] flex-1 gap-2">
      <div className="relative flex-1">
        <ScanLine className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input
          ref={inputRef}
          autoFocus={autoFocus}
          aria-label={label}
          autoComplete="off"
          className="pl-8 font-mono text-xs"
          placeholder={placeholder ?? label}
          value={scan.value}
          onChange={(e) => scan.setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              scan.submit(e.currentTarget.value);
            }
          }}
        />
      </div>
      <Button
        type="button"
        variant="outline"
        disabled={!scan.value.trim()}
        onClick={() => scan.submit(scan.value)}
      >
        {scan.busy ? "Checking..." : buttonText}
      </Button>
    </div>
  );
}

export function ScanNotice({ scan }: { scan: Scan }) {
  if (!scan.message && scan.refused.length === 0) return null;
  return (
    <div className="space-y-2">
      {scan.refused.map((r) => (
        <Alert
          key={r.code}
          variant="destructive"
          className="flex items-start justify-between gap-2"
        >
          <span className="min-w-0 break-words">{r.text}</span>
          <button
            type="button"
            className="shrink-0 rounded-sm opacity-70 hover:opacity-100"
            aria-label={`Dismiss the message about ${r.code}`}
            onClick={() => scan.dismiss(r.code)}
          >
            <X className="h-4 w-4" />
          </button>
        </Alert>
      ))}
      {scan.message && (
        <Alert role="status" variant={scan.message.kind}>
          {scan.message.text}
        </Alert>
      )}
    </div>
  );
}
