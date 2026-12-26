/** Small shared pieces for items: category options, photo thumbnail and variant labels. */
import { ImageOff } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { Category, InventoryItem, VariantAxis } from "@/types/api";

export const VARIANT_AXES: readonly VariantAxis[] = ["size", "colour", "material"];

export const VARIANT_AXIS_LABEL: Record<VariantAxis, string> = {
  size: "Size",
  colour: "Colour",
  material: "Material",
};

export interface CategoryRow {
  category: Category;
  isChild: boolean;
}

/** Top-level categories by name, each followed by its sub-categories. */
export function categoryRows(categories: Category[]): CategoryRow[] {
  const byName = (a: Category, b: Category) => a.name.localeCompare(b.name);
  const ids = new Set(categories.map((c) => c.id));
  const tops = categories.filter((c) => !c.parent_id || !ids.has(c.parent_id)).sort(byName);
  const rows: CategoryRow[] = [];
  const visit = (category: Category, isChild: boolean) => {
    rows.push({ category, isChild });
    for (const child of categories.filter((c) => c.parent_id === category.id).sort(byName)) {
      visit(child, true);
    }
  };
  for (const top of tops) visit(top, false);
  return rows;
}

export function CategoryOptions({ categories }: { categories: Category[] }) {
  return (
    <>
      {categoryRows(categories).map(({ category, isChild }) => (
        <option key={category.id} value={category.id}>
          {isChild ? "\u00a0\u00a0\u00a0\u2013 " : ""}
          {category.name}
          {category.name_bn ? ` (${category.name_bn})` : ""}
        </option>
      ))}
    </>
  );
}

export function categoryPath(item: InventoryItem): string {
  if (!item.category_name) return "—";
  return item.parent_category_name
    ? `${item.parent_category_name} › ${item.category_name}`
    : item.category_name;
}

export function ItemThumb({ item }: { item: InventoryItem }) {
  if (!item.thumb_url) {
    return (
      <span
        aria-hidden
        className="flex h-10 w-10 shrink-0 items-center justify-center rounded border bg-muted/40 text-muted-foreground/50"
      >
        <ImageOff className="h-4 w-4" />
      </span>
    );
  }
  return (
    <img
      src={item.thumb_url}
      alt=""
      loading="lazy"
      className="h-10 w-10 shrink-0 rounded border bg-background object-contain"
    />
  );
}

/** Option values of a variant in a fixed order, e.g. ["24 cm", "Red"]. */
export function variantValues(item: InventoryItem): string[] {
  return VARIANT_AXES.map((axis) => item.variant_attributes?.[axis]).filter(
    (v): v is string => Boolean(v)
  );
}

/** Whole words only: "Red" is not in "Covered pan". */
function hasWord(text: string, word: string): boolean {
  const literal = word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![\\p{L}\\p{M}\\p{N}])${literal}(?![\\p{L}\\p{M}\\p{N}])`, "iu").test(text);
}

/** `hideNamed` leaves out values that the item name already contains. */
export function VariantChips({
  item,
  hideNamed = false,
}: {
  item: InventoryItem;
  hideNamed?: boolean;
}) {
  const values = variantValues(item).filter((value) => !hideNamed || !hasWord(item.name, value));
  return (
    <>
      {values.map((value) => (
        <Badge key={value} variant="secondary" className="text-[10px]">
          {value}
        </Badge>
      ))}
    </>
  );
}
