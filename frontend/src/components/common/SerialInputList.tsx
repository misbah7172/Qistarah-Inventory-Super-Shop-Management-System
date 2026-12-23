import { Plus, QrCode, X } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

interface SerialInputListProps {
  serials: string[];
  onChange: (nextSerials: string[]) => void;
  expectedQuantity?: number;
  helperText?: string;
  compact?: boolean;
}

export function SerialInputList({
  serials,
  onChange,
  expectedQuantity,
  helperText = "Scan supplier S/N stickers one by one (Enter to add), or leave blank to auto-generate sequential serials.",
  compact = false,
}: SerialInputListProps) {
  const [draft, setDraft] = useState("");
  const [dupMsg, setDupMsg] = useState<string | null>(null);

  const addRawInput = (raw: string) => {
    const tokens = raw
      .split(/[\r\n,;]+/)
      .map((t) => t.trim())
      .filter(Boolean);
    if (tokens.length === 0) return;

    const existingLower = new Set(serials.map((s) => s.toLowerCase()));
    const added: string[] = [];
    let skipped = 0;

    for (const tok of tokens) {
      const low = tok.toLowerCase();
      if (existingLower.has(low)) {
        skipped += 1;
        continue;
      }
      existingLower.add(low);
      added.push(tok);
    }

    if (added.length > 0) {
      onChange([...serials, ...added]);
      setDraft("");
    }
    setDupMsg(skipped > 0 ? "Duplicate serial skipped." : null);
  };

  const countMismatch =
    expectedQuantity !== undefined &&
    expectedQuantity > 0 &&
    serials.length > 0 &&
    serials.length !== expectedQuantity;

  return (
    <div className={compact ? "space-y-1.5" : "space-y-2 rounded-md border bg-muted/30 p-2.5"}>
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 text-xs font-medium">
          <QrCode className="h-3.5 w-3.5 text-primary" />
          Serial Numbers ({serials.length} scanned)
        </span>
        {serials.length > 0 && (
          <button
            type="button"
            className="text-[11px] text-muted-foreground hover:text-destructive"
            onClick={() => {
              onChange([]);
              setDupMsg(null);
            }}
          >
            Clear all
          </button>
        )}
      </div>

      <div className="flex items-center gap-1.5">
        <Input
          className="h-8 flex-1 bg-background font-mono text-xs"
          placeholder="Scan or type S/N (e.g. S/N:R22611030165) & press Enter..."
          value={draft}
          onChange={(e) => {
            setDraft(e.target.value);
            if (dupMsg) setDupMsg(null);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              addRawInput(draft);
            }
          }}
        />
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="h-8 px-2.5 text-xs"
          disabled={!draft.trim()}
          onClick={() => addRawInput(draft)}
        >
          <Plus className="h-3.5 w-3.5" />
          Add
        </Button>
      </div>

      {dupMsg && <p className="text-[11px] text-amber-600">{dupMsg}</p>}
      {countMismatch && (
        <p className="text-[11px] text-destructive">
          Scanned {serials.length} serial(s) does not match Quantity ({expectedQuantity}).
        </p>
      )}

      {serials.length > 0 ? (
        <div className="flex flex-wrap gap-1.5">
          {serials.map((sn) => (
            <Badge
              key={sn}
              variant="secondary"
              className="gap-1 py-0.5 pl-2 pr-1 font-mono text-[11px]"
            >
              <span>{sn}</span>
              <button
                type="button"
                aria-label={`Remove ${sn}`}
                className="rounded p-0.5 hover:bg-muted"
                onClick={() => onChange(serials.filter((s) => s !== sn))}
              >
                <X className="h-3 w-3" />
              </button>
            </Badge>
          ))}
        </div>
      ) : (
        <p className="text-[11px] text-muted-foreground">{helperText}</p>
      )}
    </div>
  );
}
