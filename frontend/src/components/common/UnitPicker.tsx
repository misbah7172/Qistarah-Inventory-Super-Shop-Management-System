import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { formatNumber } from "@/components/common/StockStatusBadge";
import { Select } from "@/components/ui/select";
import { apiRequest } from "@/lib/api";
import { baseQuantity, unitKey, unitOptions, type LineUnit } from "@/lib/units";
import type { ItemUnit } from "@/types/api";

interface UnitPickerProps {
  units: ItemUnit[] | undefined;
  baseUnit: string;
  value: LineUnit;
  quantity: string | number;
  onChange: (next: LineUnit) => void;
}

/** Unit of a document line with "= 24 pcs" beneath. Shows nothing for items without packs. */
export function UnitPicker({ units, baseUnit, value, quantity, onChange }: UnitPickerProps) {
  const options = unitOptions(units, value);
  if (options.length === 0) return null;
  return (
    <div className="mt-1 space-y-0.5">
      <Select
        aria-label="Unit"
        className="h-7 px-1.5 text-xs"
        value={unitKey(value)}
        onChange={(e) => onChange(options.find((o) => unitKey(o) === e.target.value) ?? null)}
      >
        <option value="">{baseUnit}</option>
        {options.map((o) => (
          <option key={unitKey(o)} value={unitKey(o)}>
            {o?.unit_code} ({formatNumber(o?.unit_factor ?? 1)} {baseUnit})
          </option>
        ))}
      </Select>
      {value && Number(quantity) > 0 && (
        <div className="text-right text-[11px] text-muted-foreground">
          = {formatNumber(baseQuantity(quantity, value))} {baseUnit}
        </div>
      )}
    </div>
  );
}

/** Items per request; the API takes at most 100. */
const UNIT_BATCH = 100;

/** Pack units by item id, for screens whose lines come from another document. One request. */
export function useItemUnits(itemIds: string[], enabled: boolean): Map<string, ItemUnit[]> {
  const ids = [...new Set(itemIds)].sort();
  const query = useQuery({
    queryKey: ["items", "units", ids],
    queryFn: async () => {
      const found = new Map<string, ItemUnit[]>();
      for (let start = 0; start < ids.length; start += UNIT_BATCH) {
        const params = ids.slice(start, start + UNIT_BATCH).map((id) => `item_id=${id}`);
        const units = await apiRequest<Record<string, ItemUnit[]>>(
          `/items/units?${params.join("&")}`
        );
        Object.entries(units).forEach(([id, list]) => found.set(id, list));
      }
      return found;
    },
    enabled: enabled && ids.length > 0,
    staleTime: 60_000,
    // Adding a line changes the key; keep the units of the other lines meanwhile.
    placeholderData: keepPreviousData,
  });
  return query.data ?? NO_UNITS;
}

const NO_UNITS = new Map<string, ItemUnit[]>();
