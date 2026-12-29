import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { checkDigitOk } from "@/lib/scan";
import { fromScaled } from "@/lib/units";
import type { ScaleBarcodeFormat, SystemSetting } from "@/types/api";

const PREFIXES = ["02", ...Array.from({ length: 9 }, (_, i) => String(20 + i))];
const DIVISORS = [1, 10, 100, 1000, 10000];
const MAX_FORMATS = 10;

function suggested(used: string[]): ScaleBarcodeFormat {
  const free = ["20", ...PREFIXES].find((p) => !used.includes(p)) ?? "20";
  return {
    prefix: free,
    item_digits: 5,
    value_type: "weight",
    value_digits: 5,
    divisor: 1000,
    verify_check_digit: true,
  };
}

/** What a label says, read the way the server reads it. */
function readLabel(code: string, formats: ScaleBarcodeFormat[], symbol: string) {
  if (!/^\d{13}$/.test(code)) return { ok: false, text: "Enter all 13 digits of the label." };
  const format = formats.find((f) => code.startsWith(f.prefix));
  if (!format) return { ok: false, text: `No format starts with ${code.slice(0, 2)}.` };
  const itemEnd = 2 + format.item_digits;
  const item = Number(code.slice(2, itemEnd));
  const digits = BigInt(code.slice(itemEnd, 12));
  const value = fromScaled((digits * 10_000n) / BigInt(format.divisor), 4);
  const parts = `Scale code ${item}, ${
    format.value_type === "weight" ? `${value} kg` : `price ${symbol}${value}`
  }`;
  if (format.verify_check_digit && !checkDigitOk(code)) {
    return { ok: false, text: `${parts}. The last digit (check digit) is wrong.` };
  }
  return { ok: true, text: parts };
}

interface ScaleFormatsCardProps {
  saved: ScaleBarcodeFormat[];
  canEdit: boolean;
}

export function ScaleFormatsCard({ saved, canEdit }: ScaleFormatsCardProps) {
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  // Null: nothing changed here, show what is saved.
  const [draft, setDraft] = useState<ScaleBarcodeFormat[] | null>(null);
  const [label, setLabel] = useState("");
  const formats = draft ?? saved;

  const saveMut = useMutation<SystemSetting, ApiError>({
    mutationFn: () =>
      apiRequest<SystemSetting>("/settings", {
        method: "PATCH",
        body: JSON.stringify({ scale_barcode_formats: formats }),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["settings"] });
      setDraft(null);
    },
  });

  const change = (next: ScaleBarcodeFormat[]) => {
    saveMut.reset();
    setDraft(next);
  };
  const update = (idx: number, patch: Partial<ScaleBarcodeFormat>) =>
    change(formats.map((f, i) => (i === idx ? { ...f, ...patch } : f)));
  const duplicate = new Set(formats.map((f) => f.prefix)).size !== formats.length;
  const read = label.trim() ? readLabel(label.trim(), formats, symbol) : null;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Weighing scale labels</CardTitle>
        <CardDescription>
          How the 13 digits printed by your scale are read. Leave empty if you do not use one. Set
          the scale code on each item sold by weight.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
        {saveMut.isSuccess && !draft && <Alert variant="success">Scale labels saved.</Alert>}
        {duplicate && <Alert variant="destructive">Use each start number only once.</Alert>}
        {formats.length === 0 && (
          <p className="text-sm text-muted-foreground">Scale labels are switched off.</p>
        )}
        {formats.map((f, idx) => (
          <div key={idx} className="flex flex-wrap items-end gap-3 rounded-md border p-3">
            <div className="space-y-1">
              <Label htmlFor={`scale_prefix_${idx}`}>Starts with</Label>
              <Select
                id={`scale_prefix_${idx}`}
                disabled={!canEdit}
                value={f.prefix}
                onChange={(e) => update(idx, { prefix: e.target.value })}
              >
                {PREFIXES.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor={`scale_digits_${idx}`}>Digits: scale code + value</Label>
              <Select
                id={`scale_digits_${idx}`}
                disabled={!canEdit}
                value={f.item_digits}
                onChange={(e) => {
                  const itemDigits = Number(e.target.value);
                  update(idx, { item_digits: itemDigits, value_digits: 10 - itemDigits });
                }}
              >
                {[4, 5, 6].map((n) => (
                  <option key={n} value={n}>
                    {n} + {10 - n}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor={`scale_value_${idx}`}>Value is</Label>
              <Select
                id={`scale_value_${idx}`}
                disabled={!canEdit}
                value={f.value_type}
                onChange={(e) => {
                  const value_type = e.target.value as ScaleBarcodeFormat["value_type"];
                  update(idx, { value_type, divisor: value_type === "weight" ? 1000 : 100 });
                }}
              >
                <option value="weight">Weight (kg)</option>
                <option value="price">Price</option>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor={`scale_divisor_${idx}`}>Divide by</Label>
              <Select
                id={`scale_divisor_${idx}`}
                disabled={!canEdit}
                value={f.divisor}
                onChange={(e) => update(idx, { divisor: Number(e.target.value) })}
              >
                {DIVISORS.map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </Select>
            </div>
            <label className="flex items-center gap-2 pb-2 text-sm">
              <input
                type="checkbox"
                className="h-4 w-4 rounded border-input"
                disabled={!canEdit}
                checked={f.verify_check_digit}
                onChange={(e) => update(idx, { verify_check_digit: e.target.checked })}
              />
              Check the last digit
            </label>
            {canEdit && (
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Remove scale label ${f.prefix}`}
                onClick={() => change(formats.filter((_, i) => i !== idx))}
              >
                <Trash2 className="h-4 w-4 text-destructive" />
              </Button>
            )}
          </div>
        ))}

        {formats.length > 0 && (
          <div className="max-w-md space-y-1">
            <Label htmlFor="scale_try">Try a label</Label>
            <Input
              id="scale_try"
              className="font-mono"
              inputMode="numeric"
              placeholder="Scan or type the 13 digits"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              onKeyDown={(e) => {
                // A scanner ends with Enter; selected, so the next label replaces this one.
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.currentTarget.select();
                }
              }}
            />
            {read && (
              <p
                role="status"
                className={`text-sm ${read.ok ? "text-emerald-700" : "text-destructive"}`}
              >
                {read.text}
              </p>
            )}
          </div>
        )}

        {canEdit && (
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={formats.length >= MAX_FORMATS}
              onClick={() => change([...formats, suggested(formats.map((f) => f.prefix))])}
            >
              <Plus className="h-3.5 w-3.5" />
              Add scale label
            </Button>
            {draft && (
              <>
                <Button
                  type="button"
                  size="sm"
                  disabled={duplicate || saveMut.isPending}
                  onClick={() => saveMut.mutate()}
                >
                  {saveMut.isPending ? "Saving..." : "Save"}
                </Button>
                <Button type="button" size="sm" variant="ghost" onClick={() => change(saved)}>
                  Undo
                </Button>
              </>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
