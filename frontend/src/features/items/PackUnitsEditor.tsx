import { Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { apiRequest } from "@/lib/api";
import type { ItemUnit } from "@/types/api";

/** Row of the "Pack units" section; `saved` is the unit as the API has it. */
export interface PackUnitDraft {
  key: string;
  saved: ItemUnit | null;
  unit_code: string;
  factor: string;
  buy: boolean;
  sell: boolean;
  active: boolean;
}

export function packUnitDrafts(units: ItemUnit[], copy = false): PackUnitDraft[] {
  return units
    .filter((u) => !copy || u.is_active)
    .map((u) => ({
      key: u.id,
      saved: copy ? null : u,
      unit_code: u.unit_code,
      factor: String(Number(u.factor_to_base)),
      buy: u.is_purchase_default,
      sell: u.is_sale_default,
      active: u.is_active,
    }));
}

/** Saves the section for an item that is saved already. */
export async function savePackUnits(
  itemId: string,
  before: ItemUnit[],
  rows: PackUnitDraft[]
): Promise<void> {
  const url = `/items/${itemId}/units`;
  for (const unit of before) {
    if (!rows.some((r) => r.saved?.id === unit.id)) {
      await apiRequest<void>(`${url}/${unit.id}`, { method: "DELETE" });
    }
  }
  for (const row of rows) {
    const flags = {
      is_purchase_default: row.active && row.buy,
      is_sale_default: row.active && row.sell,
    };
    if (!row.saved) {
      if (!row.unit_code.trim()) continue;
      await apiRequest<ItemUnit>(url, {
        method: "POST",
        body: JSON.stringify({
          unit_code: row.unit_code.trim(),
          factor_to_base: row.factor,
          ...flags,
        }),
      });
      continue;
    }
    const { saved } = row;
    // Only what was changed here, so another user's change is not undone.
    const changes: Record<string, unknown> = {};
    if (Number(saved.factor_to_base) !== Number(row.factor)) changes.factor_to_base = row.factor;
    if (saved.is_active !== row.active) changes.is_active = row.active;
    if (saved.is_purchase_default !== flags.is_purchase_default) {
      changes.is_purchase_default = flags.is_purchase_default;
    }
    if (saved.is_sale_default !== flags.is_sale_default) {
      changes.is_sale_default = flags.is_sale_default;
    }
    if (Object.keys(changes).length > 0) {
      await apiRequest<ItemUnit>(`${url}/${saved.id}`, {
        method: "PATCH",
        // 409 when the size is not the one this form loaded.
        body: JSON.stringify({ ...changes, expected_factor: saved.factor_to_base }),
      });
    }
  }
}

interface PackUnitsEditorProps {
  baseUnit: string;
  /** Names to suggest. */
  suggestions: string[];
  rows: PackUnitDraft[];
  onChange: (rows: PackUnitDraft[]) => void;
}

export function PackUnitsEditor({ baseUnit, suggestions, rows, onChange }: PackUnitsEditorProps) {
  const update = (key: string, patch: Partial<PackUnitDraft>) =>
    onChange(
      rows.map((r) => {
        if (r.key === key) return { ...r, ...patch };
        // One default for buying and one for selling.
        return {
          ...r,
          buy: patch.buy ? false : r.buy,
          sell: patch.sell ? false : r.sell,
        };
      })
    );
  const add = () =>
    onChange([
      ...rows,
      {
        key: crypto.randomUUID(),
        saved: null,
        unit_code: "",
        factor: "",
        buy: false,
        sell: false,
        active: true,
      },
    ]);

  return (
    <div className="space-y-2.5 rounded-md border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Label className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
          Pack units (optional)
        </Label>
        <Button type="button" variant="outline" size="sm" className="h-7 text-xs" onClick={add}>
          <Plus className="h-3.5 w-3.5" />
          Add Pack Unit
        </Button>
      </div>
      {rows.length > 0 && (
        <>
          <datalist id="pack-unit-names">
            {suggestions
              .filter((s) => s !== baseUnit)
              .map((s) => (
                <option key={s} value={s} />
              ))}
          </datalist>
          {rows.map((row) => (
            <div key={row.key} className="flex flex-wrap items-center gap-2 text-sm">
              <span>1</span>
              <Input
                aria-label="Pack unit name"
                className="h-8 w-28"
                list="pack-unit-names"
                maxLength={24}
                placeholder="carton"
                readOnly={row.saved !== null}
                value={row.unit_code}
                onChange={(e) => update(row.key, { unit_code: e.target.value })}
              />
              <span>=</span>
              <Input
                aria-label={`${baseUnit} in one pack`}
                type="number"
                min="0"
                step="any"
                className="h-8 w-24 text-right font-mono"
                placeholder="12"
                value={row.factor}
                onChange={(e) => update(row.key, { factor: e.target.value })}
              />
              <span>{baseUnit}</span>
              {(
                [
                  ["buy", "Use when buying"],
                  ["sell", "Use when selling"],
                ] as const
              ).map(([field, label]) => (
                <label key={field} className="flex items-center gap-1.5 text-xs">
                  <input
                    type="checkbox"
                    className="h-4 w-4 rounded border-input"
                    disabled={!row.active}
                    checked={row.active && row[field]}
                    onChange={(e) => update(row.key, { [field]: e.target.checked })}
                  />
                  {label}
                </label>
              ))}
              {row.saved && (
                <label className="flex items-center gap-1.5 text-xs">
                  <input
                    type="checkbox"
                    className="h-4 w-4 rounded border-input"
                    checked={row.active}
                    onChange={(e) => update(row.key, { active: e.target.checked })}
                  />
                  In use
                </label>
              )}
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label="Remove pack unit"
                onClick={() => onChange(rows.filter((r) => r.key !== row.key))}
              >
                <Trash2 className="h-3.5 w-3.5 text-destructive" />
              </Button>
            </div>
          ))}
          <p className="text-xs text-muted-foreground">
            Stock is always counted in {baseUnit}. A changed size is used on new documents only.
          </p>
        </>
      )}
    </div>
  );
}
