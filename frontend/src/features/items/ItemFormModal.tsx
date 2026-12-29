import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, ExternalLink, GitBranch, ImageOff, Plus, QrCode, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { BatchEntry } from "@/components/common/BatchPicker";
import {
  BrandSelectField,
  CategorySelectField,
  LocationSelectField,
  UnitSelectField,
} from "@/components/common/QuickAddSelects";
import { SerialInputList } from "@/components/common/SerialInputList";
import {
  formatCurrency,
  formatItemType,
  formatNumber,
} from "@/components/common/StockStatusBadge";
import {
  bomChildTypes,
  ItemQuickAddSelect,
  refreshEntityLists,
} from "@/components/common/QuickAddEntity";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { COSTS_PERMISSION } from "@/lib/costs";
import { ItemDeleteDialog } from "@/features/items/ItemDeleteDialog";
import {
  PackUnitsEditor,
  packUnitDrafts,
  savePackUnits,
  type PackUnitDraft,
} from "@/features/items/PackUnitsEditor";
import { ApiError, apiRequest } from "@/lib/api";
import {
  newTypedBatch,
  tracksBatches,
  typedBody,
  typedProblem,
  useCanReceive,
  type TypedBatch,
} from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import { trimDecimal } from "@/lib/prices";
import type { QrItemPrefill } from "@/lib/qrItemParser";
import { detectSymbology, resolveScan, SYMBOLOGY_LABELS } from "@/lib/scan";
import {
  PRODUCT_SPEC_PRESETS,
  SERVICE_SPEC_PRESETS,
  extractSafeHref,
  formatSpecLabel,
  isUrlSpecKey,
  normalizeSpecKey,
  normalizeSpecValueOnSave,
} from "@/lib/specUtils";
import type {
  BarcodeRecord,
  BarcodeResolveResponse,
  BomHeader,
  Brand,
  Category,
  FactoryCompositionLine,
  InventoryItem,
  ItemSuggestions,
  ItemType,
  ItemWithStock,
  Location,
  PaginatedResponse,
  SystemSetting,
} from "@/types/api";

interface ItemFormSaveInfo {
  item: InventoryItem;
  isNew: boolean;
  bomLineCount?: number;
  barcodeLinked?: string;
  barcodeError?: string;
  receivedQuantity?: string;
  receiveError?: string;
  photoError?: string;
  packUnitsError?: string;
}

interface ItemFormSubmitPayload {
  values: ItemFormValues;
  keepOpen?: boolean;
}

interface ItemFormModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  existingItem?: ItemWithStock | null;
  cloneFromItem?: ItemWithStock | null;
  defaultItemType?: ItemType;
  initialPrefill?: QrItemPrefill | null;
  onSaved?: (info: ItemFormSaveInfo) => void;
}

const itemSchema = z.object({
  sku: z.string().trim().min(1, "SKU is required").max(64),
  name: z.string().trim().min(1, "Name is required").max(160),
  name_bn: z.string().trim().max(160),
  item_type: z.enum([
    "goods",
    "component",
    "factory_module",
    "custom_module",
    "finished_device",
    "service",
  ]),
  category_id: z.string().optional(),
  brand_id: z.string(),
  hs_code: z
    .string()
    .trim()
    .regex(/^[A-Za-z0-9.]{0,16}$/, "Only letters, digits and dots (up to 16)"),
  vat_rate: z
    .string()
    .refine(
      (v) => /^\d{0,3}(\.\d{1,4})?$/.test(v.trim()) && Number(v) <= 100,
      "Enter 0 to 100"
    ),
  status: z.enum(["active", "discontinued", "archived"]),
  supplier: z.string().optional(),
  part_number: z.string().optional(),
  unit_of_measure: z.string().min(1),
  min_stock_threshold: z.string().refine((v) => Number(v) >= 0, "Must be >= 0"),
  unit_cost: z
    .string()
    .optional()
    .refine((v) => !v || (!Number.isNaN(Number(v)) && Number(v) >= 0), "Must be >= 0"),
  selling_price: z
    .string()
    .optional()
    .refine((v) => !v || (!Number.isNaN(Number(v)) && Number(v) >= 0), "Must be >= 0"),
  is_serialized: z.boolean(),
  track_batch: z.boolean(),
  track_expiry: z.boolean(),
  is_recurring: z.boolean(),
  billing_period_months: z
    .string()
    .optional()
    .refine(
      (v) => !v || (Number.isInteger(Number(v)) && Number(v) >= 1 && Number(v) <= 120),
      "Enter 1 to 120 months"
    ),
  description: z.string().optional(),
  notes: z.string().optional(),
  barcode: z.string().max(128, "At most 128 characters").optional(),
  scale_code: z
    .string()
    .trim()
    .regex(/^([1-9]\d{0,5})?$/, "Enter 1 to 999999")
    .optional(),
  initial_quantity: z
    .string()
    .optional()
    .refine(
      (v) => !v || (!Number.isNaN(Number(v)) && Number(v) >= 0),
      "Initial quantity must be >= 0"
    ),
  initial_location_id: z.string().optional(),
});

type ItemFormValues = z.infer<typeof itemSchema>;

interface BarcodeCheck {
  code: string;
  ok: boolean;
  text: string;
  /** The code as saved, when this item has it already. */
  registered?: string;
}

function describeOwner(
  code: string,
  res: BarcodeResolveResponse,
  itemId: string | undefined
): BarcodeCheck {
  if (res.status === "unknown") {
    return { code, ok: true, text: `Free. Prints as ${SYMBOLOGY_LABELS[detectSymbology(code).symbology]}` };
  }
  if (res.source === "scale") {
    return { code, ok: false, text: "This is a label of the weighing scale. Use the scale code." };
  }
  if (res.serial) return { code, ok: false, text: "Already in use as a serial number" };
  if (!res.item) return { code, ok: false, text: "Already in use" };
  const onPack = res.unit && Number(res.unit.unit_factor) !== 1;
  if (res.item.id === itemId) {
    return onPack
      ? { code, ok: false, text: `Already on the ${res.unit?.unit_code} of this item` }
      : {
          code,
          ok: true,
          text: "Already on this item. Saving makes it the primary code.",
          registered: res.source === "barcode" ? res.barcode_value : undefined,
        };
  }
  const pack = onPack ? `, ${res.unit?.unit_code}` : "";
  const archived = res.item.is_archived ? " (archived)" : "";
  return {
    code,
    ok: false,
    text: `Already belongs to SKU ${res.item.sku} (${res.item.name})${pack}${archived}`,
  };
}

const SHOP_ITEM_TYPES: readonly ItemType[] = ["goods", "service"];

/** Same rule as the API: brand names match ignoring case and spacing. */
function brandKey(name: string): string {
  return name.normalize("NFKC").toLowerCase().trim().replace(/\s+/g, " ");
}

export function ItemFormModal({
  open,
  onOpenChange,
  existingItem,
  cloneFromItem,
  defaultItemType = "goods",
  initialPrefill,
  onSaved,
}: ItemFormModalProps) {
  const { hasPermission } = useAuth();
  // The default counts in every branch without its own level: an existing one is changed only
  // by people who see all branches (the API answers 403 otherwise).
  const canEditDefaultLevel = !existingItem || hasPermission("branches:all");
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const contentRef = useRef<HTMLDivElement | null>(null);
  const skuInputRef = useRef<HTMLInputElement | null>(null);
  const prevTypeRef = useRef<ItemType>(defaultItemType);
  const cloneBomAppliedRef = useRef<string | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [similarSavedNotice, setSimilarSavedNotice] = useState<string | null>(null);
  const [packUnits, setPackUnits] = useState<PackUnitDraft[]>([]);
  // null until the user decides; see wholeUnitsOnly.
  const [wholeUnits, setWholeUnits] = useState<boolean | null>(null);
  const [barcodeCheck, setBarcodeCheck] = useState<BarcodeCheck | null>(null);
  const [similarAddedCount, setSimilarAddedCount] = useState(0);
  const [specRows, setSpecRows] = useState<Array<{ key: string; value: string }>>([]);
  const [withBom, setWithBom] = useState(false);
  const [bomInStockOnly, setBomInStockOnly] = useState(false);
  const [initialSerials, setInitialSerials] = useState<string[]>([]);
  const [initialBatches, setInitialBatches] = useState<TypedBatch[]>([newTypedBatch()]);
  const [bomLines, setBomLines] = useState<Array<{ child_item_id: string; quantity_per_unit: string }>>([
    { child_item_id: "", quantity_per_unit: "1" },
  ]);
  const [bomNotes, setBomNotes] = useState("");
  const [photoFile, setPhotoFile] = useState<File | null>(null);
  const [photoPreview, setPhotoPreview] = useState<string | null>(null);
  const [photoRemoved, setPhotoRemoved] = useState(false);
  const photoInputRef = useRef<HTMLInputElement | null>(null);
  const canWriteBarcodes = hasPermission("barcodes:write");
  const canScanBarcodes = hasPermission("barcodes:scan");
  const canReceiveStock = hasPermission("stock:receive");
  const canReceive = useCanReceive();
  const canWriteBoms = hasPermission("boms:write");
  // Without costs:read the cost field is hidden and never sent (the API would answer 403).
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  // The first price comes with the item; later the head-office price needs prices:manage.
  const canEditPrice = !existingItem || hasPermission("prices:manage");
  const startPrice = trimDecimal(existingItem?.selling_price);
  const cloneSource = !existingItem ? (cloneFromItem ?? null) : null;

  const categoriesQuery = useQuery({
    queryKey: ["categories"],
    queryFn: () => apiRequest<Category[]>("/categories"),
    enabled: open,
  });

  const brandsQuery = useQuery({
    queryKey: ["brands", "all"],
    queryFn: () => apiRequest<Brand[]>("/brands?include_inactive=true"),
    enabled: open,
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: open && !existingItem && canReceiveStock,
  });

  const childItemsQuery = useQuery({
    queryKey: ["items", "bom-candidates"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
    enabled: open && !existingItem && canWriteBoms,
  });

  const cloneBomQuery = useQuery({
    queryKey: ["boms", "clone-source", cloneSource?.id],
    queryFn: () =>
      apiRequest<BomHeader[]>(`/boms?output_item_id=${cloneSource?.id}&active_only=true`),
    enabled:
      open &&
      Boolean(cloneSource) &&
      canWriteBoms &&
      (cloneSource?.item_type === "custom_module" ||
        cloneSource?.item_type === "finished_device"),
  });

  const cloneFactoryCompQuery = useQuery({
    queryKey: ["boms", "factory-composition", "clone-source", cloneSource?.id],
    queryFn: () =>
      apiRequest<FactoryCompositionLine[]>(`/boms/factory-composition/${cloneSource?.id}`),
    enabled:
      open &&
      Boolean(cloneSource) &&
      canWriteBoms &&
      cloneSource?.item_type === "factory_module",
  });

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: () => apiRequest<SystemSetting>("/settings"),
    enabled: open,
  });

  const suggestionsQuery = useQuery({
    queryKey: ["items", "suggestions"],
    queryFn: () => apiRequest<ItemSuggestions>("/items/suggestions"),
    enabled: open,
  });

  const {
    register,
    handleSubmit,
    reset,
    watch,
    getValues,
    setValue,
    formState: { errors },
  } = useForm<ItemFormValues>({
    resolver: zodResolver(itemSchema),
    defaultValues: {
      sku: "",
      name: "",
      item_type: defaultItemType,
      name_bn: "",
      category_id: "",
      brand_id: "",
      hs_code: "",
      vat_rate: "0",
      status: "active",
      unit_of_measure: "pcs",
      min_stock_threshold: "0",
      unit_cost: "0",
      selling_price: "",
      is_serialized: defaultItemType === "custom_module" || defaultItemType === "finished_device",
      track_batch: false,
      track_expiry: false,
      is_recurring: false,
      billing_period_months: "12",
      barcode: "",
      scale_code: "",
      initial_quantity: "0",
      initial_location_id: "",
    },
  });

  const selectedType = watch("item_type");
  const currentUnit = watch("unit_of_measure");
  // Until the user decides: as the edited or cloned item, else whole for pcs (as the API does).
  const sourceItem = existingItem ?? cloneFromItem;
  const isSerialized = selectedType !== "service" && watch("is_serialized");
  const canTrackBatches = selectedType === "goods" && !isSerialized;
  // Switched on the item page later, where the stock that exists is dealt with.
  const batchFlags = {
    track_batch: canTrackBatches && watch("track_batch"),
    track_expiry: canTrackBatches && watch("track_expiry"),
  };
  const canReceiveFirst = canReceive(batchFlags);
  // A serial number is one whole unit.
  const wholeUnitsOnly =
    isSerialized ||
    (wholeUnits ??
      (sourceItem?.unit_of_measure === currentUnit
        ? sourceItem.whole_units_only
        : currentUnit === "pcs"));
  const skuField = register("sku");
  const barcodeField = register("barcode");
  const canHaveScaleCode =
    selectedType !== "service" &&
    !wholeUnitsOnly &&
    ["kg", "g", "gm", "gram"].includes(currentUnit.toLowerCase());

  useEffect(() => {
    if (existingItem) {
      prevTypeRef.current = selectedType;
      return;
    }

    const typeChanged = prevTypeRef.current !== selectedType;
    prevTypeRef.current = selectedType;

    if (typeChanged) {
      setValue(
        "is_serialized",
        selectedType === "custom_module" || selectedType === "finished_device"
      );
    }

    if (["goods", "component", "service"].includes(selectedType)) {
      if (typeChanged) {
        setWithBom(false);
      }
      if (selectedType === "service") {
        if (typeChanged) {
          setValue("min_stock_threshold", "0");
          setValue("initial_quantity", "0");
          if (getValues("unit_of_measure") === "pcs" && !initialPrefill?.unit_of_measure) {
            setValue("unit_of_measure", "service");
          }
        }
      } else if (typeChanged && getValues("unit_of_measure") === "service") {
        setValue("unit_of_measure", "pcs");
      }
    } else {
      if (typeChanged && getValues("unit_of_measure") === "service") {
        setValue("unit_of_measure", "pcs");
      }
      setBomLines((prev) =>
        prev.map((line) => {
          if (!line.child_item_id) return line;
          const child = (childItemsQuery.data?.items ?? []).find(
            (i) => i.id === line.child_item_id
          );
          if (!child) return line;
          if (selectedType === "factory_module" && child.item_type !== "component") {
            return { ...line, child_item_id: "" };
          }
          if (selectedType === "custom_module" && child.item_type === "finished_device") {
            return { ...line, child_item_id: "" };
          }
          return line;
        })
      );
    }
  }, [selectedType, existingItem, getValues, setValue, initialPrefill?.unit_of_measure, childItemsQuery.data]);

  useEffect(() => {
    if (open) {
      setTimeout(() => {
        if (contentRef.current) {
          contentRef.current.scrollTop = 0;
        }
      }, 0);
      setSimilarSavedNotice(null);
      setSimilarAddedCount(0);
      cloneBomAppliedRef.current = null;
      if (existingItem) {
        prevTypeRef.current = existingItem.item_type;
        reset({
          sku: existingItem.sku,
          name: existingItem.name,
          item_type: existingItem.item_type,
          category_id: existingItem.category_id ?? "",
          name_bn: existingItem.name_bn ?? "",
          brand_id: existingItem.brand_id ?? "",
          hs_code: existingItem.hs_code ?? "",
          vat_rate: String(Number(existingItem.vat_rate)),
          status: existingItem.status,
          supplier: existingItem.supplier ?? "",
          part_number: existingItem.part_number ?? "",
          unit_of_measure: existingItem.unit_of_measure,
          min_stock_threshold: existingItem.min_stock_threshold,
          unit_cost: existingItem.unit_cost ?? "0",
          selling_price: trimDecimal(existingItem.selling_price),
          is_serialized: existingItem.is_serialized,
          track_batch: existingItem.track_batch,
          track_expiry: existingItem.track_expiry,
          is_recurring: existingItem.is_recurring ?? false,
          billing_period_months: String(existingItem.billing_period_months ?? 12),
          description: existingItem.description ?? "",
          notes: existingItem.notes ?? "",
          barcode: "",
          scale_code: existingItem.scale_code ? String(existingItem.scale_code) : "",
          initial_quantity: "0",
          initial_location_id: "",
        });
        const existingSpecs = Object.entries(existingItem.attributes ?? {}).map(
          ([key, value]) => ({ key: formatSpecLabel(key), value })
        );
        setSpecRows(existingSpecs);
      } else if (cloneFromItem) {
        prevTypeRef.current = cloneFromItem.item_type;
        reset({
          sku: "",
          name: cloneFromItem.name,
          item_type: cloneFromItem.item_type,
          category_id: cloneFromItem.category_id ?? "",
          name_bn: cloneFromItem.name_bn ?? "",
          brand_id: cloneFromItem.brand_id ?? "",
          hs_code: cloneFromItem.hs_code ?? "",
          vat_rate: String(Number(cloneFromItem.vat_rate)),
          status: "active",
          supplier: cloneFromItem.supplier ?? "",
          part_number: "",
          unit_of_measure: cloneFromItem.unit_of_measure,
          min_stock_threshold: cloneFromItem.min_stock_threshold,
          unit_cost: cloneFromItem.unit_cost ?? "0",
          selling_price: trimDecimal(cloneFromItem.selling_price),
          is_serialized: cloneFromItem.is_serialized,
          track_batch: cloneFromItem.track_batch,
          track_expiry: cloneFromItem.track_expiry,
          is_recurring: cloneFromItem.is_recurring ?? false,
          billing_period_months: String(cloneFromItem.billing_period_months ?? 12),
          description: cloneFromItem.description ?? "",
          notes: cloneFromItem.notes ?? "",
          barcode: "",
          scale_code: "",
          initial_quantity: "0",
          initial_location_id: "",
        });
        const clonedSpecs = Object.entries(cloneFromItem.attributes ?? {}).map(
          ([key, value]) => ({ key: formatSpecLabel(key), value })
        );
        setSpecRows(clonedSpecs);
        setTimeout(() => skuInputRef.current?.focus(), 40);
      } else {
        const preType = initialPrefill?.item_type ?? defaultItemType;
        prevTypeRef.current = preType;
        reset({
          sku: initialPrefill?.sku ?? "",
          name: initialPrefill?.name ?? "",
          item_type: preType,
          category_id: "",
          name_bn: "",
          brand_id: "",
          hs_code: "",
          vat_rate: "0",
          status: "active",
          supplier: initialPrefill?.supplier ?? "",
          part_number: initialPrefill?.part_number ?? "",
          unit_of_measure:
            initialPrefill?.unit_of_measure ?? (preType === "service" ? "service" : "pcs"),
          min_stock_threshold: initialPrefill?.min_stock_threshold ?? "0",
          unit_cost: "0",
          selling_price: "",
          is_serialized: preType === "custom_module" || preType === "finished_device",
          track_batch: false,
          track_expiry: false,
          is_recurring: initialPrefill?.is_recurring ?? false,
          billing_period_months: initialPrefill?.billing_period_months ?? "12",
          description: initialPrefill?.description ?? "",
          notes: initialPrefill?.notes ?? "",
          barcode: initialPrefill?.barcodeValue ?? "",
          scale_code: "",
          initial_quantity: initialPrefill?.initial_quantity ?? "0",
          initial_location_id: "",
        });
        const preSpecs: Array<{ key: string; value: string }> = [];
        const seenKeys = new Set<string>();
        const pushSpec = (k: string, v: string) => {
          const norm = normalizeSpecKey(k);
          if (!norm || seenKeys.has(norm) || !v.trim()) return;
          seenKeys.add(norm);
          preSpecs.push({ key: formatSpecLabel(k), value: v });
        };
        if (initialPrefill?.voltage) pushSpec("Voltage", initialPrefill.voltage);
        if (initialPrefill?.frequency) pushSpec("Frequency", initialPrefill.frequency);
        if (initialPrefill?.interface) pushSpec("Interface", initialPrefill.interface);
        if (initialPrefill?.datasheet_url) {
          pushSpec("Reference URL", initialPrefill.datasheet_url);
        }
        for (const extra of initialPrefill?.extraSpecs ?? []) {
          pushSpec(extra.key, extra.value);
        }
        setSpecRows(preSpecs);
      }
      setPackUnits(
        packUnitDrafts(existingItem?.units ?? cloneFromItem?.units ?? [], !existingItem)
      );
      setWholeUnits(null);
      setBarcodeCheck(null);
      setWithBom(false);
      setBomInStockOnly(false);
      setInitialSerials([]);
      setInitialBatches([newTypedBatch()]);
      setBomLines([{ child_item_id: "", quantity_per_unit: "1" }]);
      setBomNotes("");
      setPhotoFile(null);
      setPhotoRemoved(false);
      if (photoInputRef.current) photoInputRef.current.value = "";
    }
  }, [open, existingItem, cloneFromItem, defaultItemType, initialPrefill, reset]);

  // A scanned brand name is matched to the brand list once the list has loaded.
  const scannedBrand = !existingItem && !cloneSource ? (initialPrefill?.brand?.trim() ?? "") : "";
  const scannedBrandMatch = scannedBrand
    ? brandsQuery.data?.find((b) => b.is_active && brandKey(b.name) === brandKey(scannedBrand))
    : undefined;
  const scannedBrandId = scannedBrandMatch?.id;
  useEffect(() => {
    if (open && scannedBrandId && !getValues("brand_id")) setValue("brand_id", scannedBrandId);
  }, [open, scannedBrandId, getValues, setValue]);

  useEffect(() => {
    if (!photoFile) {
      setPhotoPreview(null);
      return;
    }
    const url = URL.createObjectURL(photoFile);
    setPhotoPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [photoFile]);

  /** Tells at once who has the scanned code. */
  const checkBarcode = async (raw: string): Promise<BarcodeCheck | null> => {
    const code = raw.trim();
    if (!code) {
      setBarcodeCheck(null);
      return null;
    }
    if (barcodeCheck?.code === code) return barcodeCheck;
    let check: BarcodeCheck;
    const detected = detectSymbology(code);
    if (code.length < 2) {
      check = { code, ok: false, text: "Too short for a barcode" };
    } else if (detected.badCheckDigit) {
      check = {
        code,
        ok: false,
        text: "The last digit does not fit, scan again. An old code can be added under Barcodes.",
      };
    } else if (!canScanBarcodes) {
      return null; // The server checks it on saving.
    } else {
      try {
        check = describeOwner(code, await resolveScan(code), existingItem?.id);
      } catch {
        return null;
      }
    }
    // Skipped when another code was typed meanwhile.
    if ((getValues("barcode") ?? "").trim() === code) setBarcodeCheck(check);
    return check;
  };

  /** Links the code as the primary one of the base unit; it may be on the item already. */
  const saveBarcode = async (itemId: string, code: string) => {
    if (existingItem) {
      const own = await apiRequest<BarcodeRecord[]>(`/barcodes?item_id=${itemId}`);
      const wanted = barcodeCheck?.code === code ? barcodeCheck.registered : code;
      const same = own.find((b) => !b.item_unit_id && b.barcode_value === wanted);
      if (same) {
        await apiRequest(`/barcodes/${same.id}`, {
          method: "PATCH",
          body: JSON.stringify({ is_primary: true }),
        });
        return;
      }
    }
    await apiRequest("/barcodes", {
      method: "POST",
      body: JSON.stringify({
        barcode_value: code,
        // Longer texts (scanned QR data) do not fit in bars.
        ...(code.length > 32 ? { symbology: "QR" } : {}),
        entity_type: "item",
        item_id: itemId,
        is_primary: true,
      }),
    });
  };

  /** The item is already saved, so a failure is only reported. */
  const trySaveBarcode = async (itemId: string, raw: string | undefined) => {
    const code = raw?.trim();
    if (!code || !canWriteBarcodes) return {};
    try {
      await saveBarcode(itemId, code);
      return { barcodeLinked: code };
    } catch (err) {
      return { barcodeError: err instanceof Error ? err.message : "Could not save the barcode" };
    }
  };

  /** Saves the chosen photo. The item is already saved, so a failure is only reported. */
  const savePhoto = async (itemId: string): Promise<string | undefined> => {
    try {
      if (photoFile) {
        const body = new FormData();
        body.append("file", photoFile);
        await apiRequest<InventoryItem>(`/items/${itemId}/image`, { method: "PUT", body });
      } else if (photoRemoved && existingItem?.image_url) {
        await apiRequest<void>(`/items/${itemId}/image`, { method: "DELETE" });
      }
      return undefined;
    } catch (err) {
      return err instanceof Error ? err.message : "Could not save the photo";
    }
  };

  /** Saves the pack units of a saved item; a failure is only reported, like the photo. */
  const trySavePackUnits = async (itemId: string): Promise<string | undefined> => {
    try {
      await savePackUnits(itemId, existingItem?.units ?? [], packUnits);
      return undefined;
    } catch (err) {
      return err instanceof Error ? err.message : "Could not save the pack units";
    }
  };

  useEffect(() => {
    if (!open || !cloneSource || !canWriteBoms) return;
    if (cloneBomAppliedRef.current === cloneSource.id) return;

    if (
      cloneSource.item_type === "custom_module" ||
      cloneSource.item_type === "finished_device"
    ) {
      if (!cloneBomQuery.data) return;
      cloneBomAppliedRef.current = cloneSource.id;
      const activeBom = cloneBomQuery.data.find((b) => b.is_active) ?? cloneBomQuery.data[0];
      if (activeBom && activeBom.lines.length > 0) {
        setWithBom(true);
        setBomLines(
          activeBom.lines.map((l) => ({
            child_item_id: l.child_item_id,
            quantity_per_unit: String(Number(l.quantity_per_unit)),
          }))
        );
        setBomNotes(activeBom.notes ?? "");
      }
    } else if (cloneSource.item_type === "factory_module") {
      if (!cloneFactoryCompQuery.data) return;
      cloneBomAppliedRef.current = cloneSource.id;
      if (cloneFactoryCompQuery.data.length > 0) {
        setWithBom(true);
        setBomLines(
          cloneFactoryCompQuery.data.map((l) => ({
            child_item_id: l.component_item_id,
            quantity_per_unit: String(Number(l.quantity_per_module)),
          }))
        );
        setBomNotes(cloneFactoryCompQuery.data[0]?.notes ?? "");
      }
    }
  }, [open, cloneSource, canWriteBoms, cloneBomQuery.data, cloneFactoryCompQuery.data]);

  const allChildCandidates = childItemsQuery.data?.items ?? [];
  const allowedBomChildren = allChildCandidates.filter((item) => {
    if (item.item_type === "service") return false;
    if (bomInStockOnly && Number(item.total_available) <= 0) return false;
    if (selectedType === "factory_module") return item.item_type === "component";
    if (selectedType === "custom_module") return item.item_type !== "finished_device";
    return true;
  });

  const estimatedBomCost = bomLines.reduce((sum, line) => {
    const child = allChildCandidates.find((i) => i.id === line.child_item_id);
    if (!child) return sum;
    return sum + Number(child.unit_cost || 0) * Number(line.quantity_per_unit || 0);
  }, 0);

  const mutation = useMutation<ItemFormSaveInfo & { keepOpen?: boolean }, ApiError, ItemFormSubmitPayload>({
    onMutate: () => {
      setSimilarSavedNotice(null);
    },
    mutationFn: async ({ values, keepOpen }) => {
      if (canWriteBarcodes && values.barcode?.trim()) {
        const check = await checkBarcode(values.barcode);
        if (check && !check.ok) throw new Error(`Barcode: ${check.text}`);
      }
      const scale_code =
        canHaveScaleCode && values.scale_code ? Number(values.scale_code) : null;
      const attributes: Record<string, string> = {};
      for (const row of specRows) {
        const cleanKey = normalizeSpecKey(row.key);
        const cleanVal = normalizeSpecValueOnSave(cleanKey, row.value);
        if (cleanKey && cleanVal) {
          attributes[cleanKey] = cleanVal;
        }
      }

      if (existingItem) {
        const updated = await apiRequest<InventoryItem>(`/items/${existingItem.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            name: values.name,
            category_id: values.category_id || null,
            name_bn: values.name_bn || null,
            brand_id: values.brand_id || null,
            hs_code: values.hs_code || null,
            vat_rate: values.vat_rate.trim() || "0",
            status: values.status,
            supplier: values.supplier || null,
            part_number: values.part_number || null,
            unit_of_measure: values.unit_of_measure,
            whole_units_only: wholeUnitsOnly,
            scale_code,
            ...(canEditDefaultLevel ? { min_stock_threshold: values.min_stock_threshold } : {}),
            ...(canSeeCosts
              ? { unit_cost: values.unit_cost?.trim() ? values.unit_cost.trim() : "0" }
              : {}),
            // Only when changed here: somebody may have changed the price list meanwhile.
            ...(canEditPrice && (values.selling_price ?? "").trim() !== startPrice
              ? { selling_price: (values.selling_price ?? "").trim() || null }
              : {}),
            is_serialized: values.is_serialized,
            is_recurring: existingItem.item_type === "service" ? values.is_recurring : false,
            billing_period_months:
              existingItem.item_type === "service" && values.is_recurring
                ? Number(values.billing_period_months || "12")
                : null,
            description: values.description || null,
            notes: values.notes || null,
            attributes,
          }),
        });
        return {
          item: updated,
          isNew: false,
          photoError: await savePhoto(updated.id),
          packUnitsError: await trySavePackUnits(updated.id),
          ...(await trySaveBarcode(updated.id, values.barcode)),
        };
      }

      if (canReceiveFirst) {
        const problem = typedProblem(initialBatches, batchFlags, values.initial_quantity ?? "");
        if (problem) throw new Error(`Initial stock: ${problem}.`);
      }

      const validBomLines = withBom
        ? bomLines
            .filter((l) => l.child_item_id)
            .map((l) => ({
              child_item_id: l.child_item_id,
              quantity_per_unit: l.quantity_per_unit,
            }))
        : [];

      if (withBom && validBomLines.length === 0) {
        throw new Error(
          "Select at least one component or module for the BOM, or switch to Item Only."
        );
      }
      if (withBom && validBomLines.some((l) => Number(l.quantity_per_unit) <= 0)) {
        throw new Error("Every BOM line quantity must be greater than 0.");
      }

      const created = await apiRequest<InventoryItem>("/items", {
        method: "POST",
        body: JSON.stringify({
          sku: values.sku,
          name: values.name,
          item_type: values.item_type,
          category_id: values.category_id || null,
          name_bn: values.name_bn || null,
          brand_id: values.brand_id || null,
          hs_code: values.hs_code || null,
          vat_rate: values.vat_rate.trim() || "0",
          supplier: values.supplier || null,
          part_number: values.part_number || null,
          unit_of_measure: values.unit_of_measure,
          whole_units_only: wholeUnitsOnly,
          scale_code,
          min_stock_threshold: values.min_stock_threshold,
          ...(canSeeCosts
            ? { unit_cost: values.unit_cost?.trim() ? values.unit_cost.trim() : "0" }
            : {}),
          selling_price: values.selling_price?.trim() ? values.selling_price.trim() : null,
          is_serialized: values.is_serialized,
          track_batch: canTrackBatches && values.track_batch,
          track_expiry: canTrackBatches && values.track_expiry,
          is_recurring: values.item_type === "service" ? values.is_recurring : false,
          billing_period_months:
            values.item_type === "service" && values.is_recurring
              ? Number(values.billing_period_months || "12")
              : null,
          description: values.description || null,
          notes: values.notes || null,
          attributes,
          bom_lines: validBomLines,
          bom_notes: withBom && bomNotes.trim() ? bomNotes.trim() : null,
        }),
      });

      const photoError = await savePhoto(created.id);
      const packUnitsError = await trySavePackUnits(created.id);

      const { barcodeLinked, barcodeError } = await trySaveBarcode(created.id, values.barcode);

      let receivedQuantity: string | undefined;
      let receiveError: string | undefined;
      const initQty = Number(values.initial_quantity || "0");
      if (values.item_type !== "service" && initQty > 0 && canReceiveFirst) {
        try {
          await apiRequest("/inventory/receive", {
            method: "POST",
            body: JSON.stringify({
              item_id: created.id,
              location_id: values.initial_location_id || null,
              quantity: String(values.initial_quantity),
              unit_cost:
                canSeeCosts && values.unit_cost?.trim() ? values.unit_cost.trim() : null,
              scanned_barcode: barcodeLinked ?? null,
              serial_numbers: values.is_serialized ? initialSerials : [],
              batches: typedBody(initialBatches, batchFlags, String(values.initial_quantity)),
              reason: initialPrefill ? "Initial stock via QR item scan" : "Initial stock",
            }),
          });
          receivedQuantity = String(values.initial_quantity);
        } catch (err) {
          receiveError = err instanceof Error ? err.message : "Could not receive initial stock";
        }
      }

      return {
        item: created,
        isNew: true,
        bomLineCount: withBom
          ? bomLines.filter((l) => l.child_item_id).length
          : undefined,
        barcodeLinked,
        barcodeError,
        receivedQuantity,
        receiveError,
        photoError,
        packUnitsError,
        keepOpen,
      };
    },
    onSuccess: (result) => {
      const { keepOpen, ...info } = result;
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["item"] });
      queryClient.invalidateQueries({ queryKey: ["variant-groups"] });
      queryClient.invalidateQueries({ queryKey: ["barcodes"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["boms"] });
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
      queryClient.invalidateQueries({ queryKey: ["serials"] });
      queryClient.invalidateQueries({ queryKey: ["items", "suggestions"] });
      void refreshEntityLists(queryClient, "item");

      if (keepOpen && info.isNew) {
        const current = getValues();
        reset({
          ...current,
          sku: "",
          part_number: "",
          barcode: "",
          scale_code: "",
          initial_quantity: "0",
        });
        setBarcodeCheck(null);
        setInitialSerials([]);
        setInitialBatches([newTypedBatch()]);
        setPhotoFile(null);
        if (photoInputRef.current) photoInputRef.current.value = "";
        setSimilarAddedCount((prev) => prev + 1);
        const notes: string[] = [];
        if (info.bomLineCount) notes.push(`${info.bomLineCount} BOM line(s)`);
        if (info.receivedQuantity) notes.push(`received ${info.receivedQuantity} ${info.item.unit_of_measure}`);
        if (info.barcodeError) notes.push(`Barcode not saved: ${info.barcodeError}`);
        if (info.receiveError) notes.push(`Stock note: ${info.receiveError}`);
        if (info.photoError) notes.push(`Photo not saved: ${info.photoError}`);
        if (info.packUnitsError) notes.push(`Pack units not saved: ${info.packUnitsError}`);
        const suffix = notes.length > 0 ? ` (${notes.join(", ")})` : "";
        setSimilarSavedNotice(
          `Saved ${info.item.sku} (${info.item.name})${suffix}. Enter the next Item Code / SKU and Model / Part Number below.`
        );
        setTimeout(() => {
          if (contentRef.current) {
            contentRef.current.scrollTop = 0;
          }
          skuInputRef.current?.focus();
        }, 40);
        onSaved?.(info);
        return;
      }

      onOpenChange(false);
      onSaved?.(info);
    },
  });

  const isService = selectedType === "service";
  const isRecurring = watch("is_recurring");
  const baseUnits = settingsQuery.data?.allowed_units ?? ["pcs", "m", "kg", "reel", "set"];
  const units = Array.from(
    new Set(
      [
        ...(isService
          ? [...baseUnits, "service", "hr", "month", "year", "license"]
          : baseUnits),
        currentUnit,
      ].filter(Boolean)
    )
  );
  const supportsBom =
    !existingItem &&
    !["goods", "component", "service"].includes(selectedType) &&
    canWriteBoms;

  // Old item types are only offered while editing, cloning or scanning such an item.
  const presetType =
    existingItem?.item_type ??
    cloneSource?.item_type ??
    initialPrefill?.item_type ??
    defaultItemType;
  const typeOptions = SHOP_ITEM_TYPES.includes(presetType)
    ? SHOP_ITEM_TYPES
    : [...SHOP_ITEM_TYPES, presetType];
  const selectedBrandId = watch("brand_id");
  const brandOptions = (brandsQuery.data ?? []).filter(
    (b) => b.is_active || b.id === selectedBrandId
  );
  const photoUrl =
    photoPreview ?? (photoRemoved ? null : (existingItem?.thumb_url ?? null));

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent
          ref={contentRef}
          className={`max-h-[88vh] overflow-y-auto p-5 ${withBom ? "max-w-3xl" : "max-w-2xl"}`}
        >
          <DialogHeader>
          <DialogTitle>
            {existingItem
              ? `Edit Item — ${existingItem.sku}`
              : cloneSource
                ? `Clone Item from ${cloneSource.sku}`
                : initialPrefill
                  ? "Add Item from Scanned QR Code"
                  : "New Inventory Item"}
            {!existingItem && similarAddedCount > 0 && (
              <Badge variant="secondary" className="ml-2 font-mono text-xs">
                +{similarAddedCount} added
              </Badge>
            )}
          </DialogTitle>
          <DialogDescription>
            {cloneSource && !existingItem
              ? `Shared details from "${cloneSource.name}" are pre-filled. Enter a new unique Item Code / SKU and Model / Part Number.`
              : initialPrefill && !existingItem
                ? "Review and edit the pre-filled details from the scanned QR code before adding to inventory."
                : "Add or update item details, pricing, stock alerts, and optional specifications."}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit((v) => mutation.mutate({ values: v, keepOpen: false }))} className="space-y-4">
          {supportsBom && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/40 px-3 py-2">
              <div className="text-xs font-medium text-muted-foreground">
                Creation Mode ({formatItemType(selectedType)})
              </div>
              <div className="inline-flex rounded-md border bg-background p-0.5">
                <button
                  type="button"
                  onClick={() => setWithBom(false)}
                  className={`rounded px-3 py-1 text-xs font-medium transition-colors ${
                    !withBom
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  Item Only
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setWithBom(true);
                    if (bomLines.length === 0) {
                      setBomLines([{ child_item_id: "", quantity_per_unit: "1" }]);
                    }
                  }}
                  className={`inline-flex items-center gap-1.5 rounded px-3 py-1 text-xs font-medium transition-colors ${
                    withBom
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <GitBranch className="h-3.5 w-3.5" />
                  With BOM
                </button>
              </div>
            </div>
          )}

          {similarSavedNotice && <Alert variant="success">{similarSavedNotice}</Alert>}

          {mutation.isError && <Alert variant="destructive">{mutation.error.message}</Alert>}

          {initialPrefill && !existingItem && (
            <div className="space-y-2 rounded-md border bg-muted/40 p-3 text-xs">
              <div className="flex flex-wrap items-center gap-2 font-medium">
                <QrCode className="h-3.5 w-3.5 text-primary" />
                <span>Scanned QR Data</span>
                <Badge variant="outline" className="max-w-full truncate font-mono text-[11px]">
                  {initialPrefill.rawCode}
                </Badge>
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="sku">Item Code / SKU</Label>
              <Input
                id="sku"
                disabled={Boolean(existingItem)}
                placeholder="Enter SKU, S/N, or item code (any string)"
                name={skuField.name}
                onChange={skuField.onChange}
                onBlur={skuField.onBlur}
                ref={(el) => {
                  skuField.ref(el);
                  skuInputRef.current = el;
                }}
              />
              {errors.sku && <p className="text-xs text-destructive">{errors.sku.message}</p>}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="item_type">Item Type</Label>
              <Select
                id="item_type"
                disabled={Boolean(existingItem)}
                {...register("item_type")}
              >
                {typeOptions.map((type) => (
                  <option key={type} value={type}>
                    {formatItemType(type)}
                  </option>
                ))}
              </Select>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="name">Item Name</Label>
              <Input id="name" placeholder="Enter item name" {...register("name")} />
              {errors.name && <p className="text-xs text-destructive">{errors.name.message}</p>}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="name_bn">Name (Bangla)</Label>
              <Input id="name_bn" lang="bn" {...register("name_bn")} />
              {errors.name_bn && (
                <p className="text-xs text-destructive">{errors.name_bn.message}</p>
              )}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="category_id">Category</Label>
              <CategorySelectField
                id="category_id"
                value={watch("category_id") ?? ""}
                onChange={(val) => setValue("category_id", val, { shouldDirty: true })}
                categories={categoriesQuery.data ?? []}
              />
            </div>
            {existingItem && (
              <div className="space-y-1.5">
                <Label htmlFor="status">Status</Label>
                <Select id="status" {...register("status")}>
                  <option value="active">Active</option>
                  <option value="discontinued">Discontinued (sell, but do not order)</option>
                  <option value="archived">Archived (hidden)</option>
                </Select>
              </div>
            )}
          </div>

          {supportsBom && withBom && (
            <div className="space-y-3 rounded-md border border-primary/30 bg-primary/5 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="flex items-center gap-1.5 text-sm font-semibold">
                    <GitBranch className="h-4 w-4 text-primary" />
                    {selectedType === "factory_module"
                      ? "Internal Component Composition (Informational)"
                      : "Bill of Materials (BOM) — Components & Modules per 1 Unit"}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {selectedType === "factory_module"
                      ? "Informational traceability of components pre-installed inside this module."
                      : "Saved and activated automatically alongside this new item."}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
                    <input
                      type="checkbox"
                      className="h-3.5 w-3.5 rounded border-input"
                      checked={bomInStockOnly}
                      onChange={(e) => setBomInStockOnly(e.target.checked)}
                    />
                    In-Stock Only
                  </label>
                  {canSeeCosts && (
                    <Badge variant="outline" className="font-mono text-xs">
                      Est. BOM Cost: {formatCurrency(estimatedBomCost, symbol)}
                    </Badge>
                  )}
                  {canSeeCosts && estimatedBomCost > 0 && (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 text-xs"
                      onClick={() => setValue("unit_cost", estimatedBomCost.toFixed(2))}
                    >
                      Use as Unit Cost
                    </Button>
                  )}
                </div>
              </div>

              <div className="space-y-2">
                {bomLines.map((line, idx) => {
                  const chosen = allChildCandidates.find((i) => i.id === line.child_item_id);
                  const selectedElsewhere = new Set(
                    bomLines
                      .filter((l, i) => i !== idx && Boolean(l.child_item_id))
                      .map((l) => l.child_item_id)
                  );
                  const rowCandidates = allowedBomChildren.filter(
                    (it) => it.id === line.child_item_id || !selectedElsewhere.has(it.id)
                  );
                  const rowCost = chosen
                    ? Number(chosen.unit_cost || 0) * Number(line.quantity_per_unit || 0)
                    : 0;
                  return (
                    <div key={idx} className="flex flex-wrap items-center gap-2">
                      <ItemQuickAddSelect
                        allowedTypes={bomChildTypes(selectedType)} allowAdd={!bomInStockOnly}
                        className="min-w-[220px] flex-1 bg-background"
                        value={line.child_item_id}
                        onChange={(v) =>
                          setBomLines((prev) =>
                            prev.map((l, i) =>
                              i === idx ? { ...l, child_item_id: v } : l
                            )
                          )
                        }
                      >
                        <option value="">
                          {rowCandidates.length === 0
                            ? "All eligible items already added"
                            : selectedType === "factory_module"
                              ? "Select component..."
                              : "Select component or module..."}
                        </option>
                        {rowCandidates.map((it) => (
                          <option key={it.id} value={it.id}>
                            [{formatItemType(it.item_type)}] {it.sku} — {it.name} (Avail:{" "}
                            {formatNumber(it.total_available)} {it.unit_of_measure}
                            {canSeeCosts && ` | ${formatCurrency(it.unit_cost, symbol)}`})
                          </option>
                        ))}
                      </ItemQuickAddSelect>
                      <Input
                        type="number"
                        min="0"
                        step="any"
                        className="w-24 bg-background text-right font-mono"
                        placeholder="Qty"
                        value={line.quantity_per_unit}
                        onChange={(e) =>
                          setBomLines((prev) =>
                            prev.map((l, i) =>
                              i === idx ? { ...l, quantity_per_unit: e.target.value } : l
                            )
                          )
                        }
                      />
                      <span className="w-20 text-right font-mono text-xs text-muted-foreground">
                        {formatCurrency(rowCost, symbol)}
                      </span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        disabled={bomLines.length <= 1}
                        onClick={() =>
                          setBomLines((prev) => prev.filter((_, i) => i !== idx))
                        }
                        aria-label="Remove BOM line"
                      >
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </div>
                  );
                })}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-8 bg-background"
                  disabled={
                    allowedBomChildren.length > 0 &&
                    bomLines.filter((l) => Boolean(l.child_item_id)).length >=
                      allowedBomChildren.length
                  }
                  onClick={() =>
                    setBomLines((prev) => [
                      ...prev,
                      { child_item_id: "", quantity_per_unit: "1" },
                    ])
                  }
                >
                  <Plus className="h-3.5 w-3.5" />
                  Add BOM Line
                </Button>
                {selectedType !== "factory_module" && (
                  <Input
                    className="h-8 flex-1 bg-background text-xs"
                    placeholder="Optional BOM notes (e.g. Initial recipe)"
                    value={bomNotes}
                    onChange={(e) => setBomNotes(e.target.value)}
                  />
                )}
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="space-y-1.5">
              <Label htmlFor="brand_id">Brand</Label>
              <BrandSelectField
                id="brand_id"
                value={selectedBrandId}
                onChange={(val) => setValue("brand_id", val, { shouldDirty: true })}
                brands={brandOptions}
                suggestedName={scannedBrandMatch ? "" : scannedBrand}
              />
              {scannedBrand && brandsQuery.data && !scannedBrandMatch && !selectedBrandId && (
                <p className="text-xs text-muted-foreground">
                  Scanned brand &quot;{scannedBrand}&quot; is not in the list.
                </p>
              )}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="supplier">{isService ? "Provider / Vendor" : "Supplier"}</Label>
              <Input
                id="supplier"
                list="qistarah-supplier-suggestions"
                placeholder={isService ? "Enter service provider or vendor" : "Enter supplier name"}
                {...register("supplier")}
              />
              <datalist id="qistarah-supplier-suggestions">
                {(suggestionsQuery.data?.suppliers ?? []).map((s) => (
                  <option key={s} value={s} />
                ))}
              </datalist>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="part_number">
                {isService ? "Plan / Service Code" : "Model / Part Number"}
              </Label>
              <Input
                id="part_number"
                placeholder={isService ? "e.g. Yearly Renewal, Pro Plan" : "Enter model or part number"}
                {...register("part_number")}
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="space-y-1.5">
              <Label htmlFor="unit_of_measure">
                {isService ? "Billing / Service Unit" : "Unit of Measure"}
              </Label>
              <UnitSelectField
                id="unit_of_measure"
                value={currentUnit}
                onChange={(val) =>
                  setValue("unit_of_measure", val, {
                    shouldDirty: true,
                    shouldValidate: true,
                  })
                }
                units={units}
              />
            </div>
            {!isService && (
              <>
                <div className="space-y-1.5">
                  <Label htmlFor="min_stock_threshold">Default reorder level (all branches)</Label>
                  <Input
                    id="min_stock_threshold"
                    type="number"
                    min="0"
                    step="any"
                    readOnly={!canEditDefaultLevel}
                    title={
                      canEditDefaultLevel
                        ? "A branch can have its own level on the item page"
                        : "Only people who see all branches can change this. Set the level of your branch on the item page."
                    }
                    className={canEditDefaultLevel ? undefined : "bg-muted text-muted-foreground"}
                    {...register("min_stock_threshold")}
                  />
                </div>
                <div className="flex items-end pb-2">
                  <label className="flex items-center gap-2 text-sm font-medium">
                    <input
                      type="checkbox"
                      className="h-4 w-4 rounded border-input"
                      disabled={
                        Boolean(existingItem) &&
                        (Number(existingItem?.total_on_hand ?? 0) > 0 ||
                          Number(existingItem?.total_reserved ?? 0) > 0)
                      }
                      {...register("is_serialized")}
                    />
                    Individually Serialized
                  </label>
                </div>
                {canTrackBatches && (
                  <div className="space-y-1 self-end pb-2 text-sm">
                    <div className="flex flex-wrap gap-4 font-medium">
                      <label className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          className="h-4 w-4 rounded border-input"
                          disabled={Boolean(existingItem)}
                          {...register("track_batch")}
                        />
                        Batch numbers
                      </label>
                      <label className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          className="h-4 w-4 rounded border-input"
                          disabled={Boolean(existingItem)}
                          {...register("track_expiry")}
                        />
                        Expiry dates
                      </label>
                    </div>
                    <p className="text-xs text-muted-foreground">
                      {existingItem
                        ? "Change this on the item page, under Batch tracking."
                        : "Every delivery then needs them. Expired goods are not sold."}
                    </p>
                  </div>
                )}
              </>
            )}
          </div>

          {(canWriteBarcodes || canHaveScaleCode) && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {canWriteBarcodes && (
                <div className="space-y-1.5">
                  <Label htmlFor="barcode">Barcode (scan to set primary)</Label>
                  <Input
                    id="barcode"
                    autoComplete="off"
                    className="font-mono"
                    {...barcodeField}
                    onBlur={(e) => {
                      void barcodeField.onBlur(e);
                      void checkBarcode(e.target.value);
                    }}
                    onKeyDown={(e) => {
                      // The scanner sends Enter: check the code, do not save the item.
                      if (e.key === "Enter") {
                        e.preventDefault();
                        void checkBarcode(e.currentTarget.value);
                      }
                    }}
                  />
                  {errors.barcode ? (
                    <p className="text-xs text-destructive">{errors.barcode.message}</p>
                  ) : (
                    barcodeCheck &&
                    barcodeCheck.code === (watch("barcode") ?? "").trim() && (
                      <p
                        role="status"
                        className={`text-xs ${
                          barcodeCheck.ok ? "text-muted-foreground" : "text-destructive"
                        }`}
                      >
                        {barcodeCheck.text}
                      </p>
                    )
                  )}
                </div>
              )}
              {canHaveScaleCode && (
                <div className="space-y-1.5">
                  <Label htmlFor="scale_code">Scale code</Label>
                  <Input
                    id="scale_code"
                    inputMode="numeric"
                    placeholder="Number of this item on the scale"
                    {...register("scale_code")}
                  />
                  {errors.scale_code && (
                    <p className="text-xs text-destructive">{errors.scale_code.message}</p>
                  )}
                </div>
              )}
            </div>
          )}

          {!isService && (
            <label className="flex items-center gap-2 text-sm font-medium">
              <input
                type="checkbox"
                className="h-4 w-4 rounded border-input"
                checked={wholeUnitsOnly}
                disabled={isSerialized}
                onChange={(e) => setWholeUnits(e.target.checked)}
              />
              Whole units only (no half {currentUnit})
            </label>
          )}

          <PackUnitsEditor
            baseUnit={currentUnit}
            suggestions={[...new Set(["carton", "box", "dozen", "pack", ...units])]}
            rows={packUnits}
            onChange={setPackUnits}
          />

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {canSeeCosts && (
              <div className="space-y-1.5">
                <Label htmlFor="unit_cost">
                  {isService ? "Service Cost (optional)" : "Unit Cost (Avg / Standard)"}
                </Label>
                <Input
                  id="unit_cost"
                  type="number"
                  min="0"
                  step="any"
                  placeholder="0.00"
                  {...register("unit_cost")}
                />
                {errors.unit_cost && (
                  <p className="text-xs text-destructive">{errors.unit_cost.message}</p>
                )}
              </div>
            )}
            <div className="space-y-1.5">
              <Label htmlFor="selling_price">
                {isService
                  ? "Service Price / Rate, incl. VAT (optional)"
                  : "Retail Price, incl. VAT (optional)"}
              </Label>
              <Input
                id="selling_price"
                type="number"
                min="0"
                step="any"
                placeholder="0.00"
                readOnly={!canEditPrice}
                className={canEditPrice ? undefined : "bg-muted"}
                {...register("selling_price")}
              />
              {existingItem && (
                <p className="text-xs text-muted-foreground">
                  {canEditPrice
                    ? "Head-office price from today. More prices: Price List."
                    : "Only head office can change this. Branch prices: Price List."}
                </p>
              )}
              {errors.selling_price && (
                <p className="text-xs text-destructive">{errors.selling_price.message}</p>
              )}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="vat_rate">VAT %</Label>
              <Input
                id="vat_rate"
                type="number"
                min="0"
                max="100"
                step="any"
                {...register("vat_rate")}
              />
              {errors.vat_rate ? (
                <p className="text-xs text-destructive">{errors.vat_rate.message}</p>
              ) : (
                <p className="text-xs text-muted-foreground">
                  Saved for later. Not added to bills yet.
                </p>
              )}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="hs_code">HS code</Label>
              <Input id="hs_code" className="font-mono" {...register("hs_code")} />
              {errors.hs_code && (
                <p className="text-xs text-destructive">{errors.hs_code.message}</p>
              )}
            </div>
          </div>

          <div className="flex items-center gap-3 rounded-md border p-3">
            {photoUrl ? (
              <img
                src={photoUrl}
                alt="Item photo"
                className="h-16 w-16 shrink-0 rounded border bg-background object-contain"
              />
            ) : (
              <span className="flex h-16 w-16 shrink-0 items-center justify-center rounded border bg-muted/40 text-muted-foreground/50">
                <ImageOff className="h-5 w-5" />
              </span>
            )}
            <div className="min-w-0 flex-1 space-y-1.5">
              <Label htmlFor="photo">Photo</Label>
              <Input
                id="photo"
                ref={photoInputRef}
                type="file"
                accept="image/*"
                onChange={(e) => setPhotoFile(e.target.files?.[0] ?? null)}
              />
            </div>
            {photoUrl && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  if (photoFile) {
                    setPhotoFile(null);
                    if (photoInputRef.current) photoInputRef.current.value = "";
                  } else {
                    setPhotoRemoved(true);
                  }
                }}
              >
                Remove
              </Button>
            )}
          </div>

          {isService && (
            <div className="space-y-3 rounded-md border bg-muted/30 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <input
                    type="checkbox"
                    className="h-4 w-4 rounded border-input"
                    checked={isRecurring}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setValue("is_recurring", next);
                      if (next && !getValues("billing_period_months")) {
                        setValue("billing_period_months", "12");
                      }
                      if (next && getValues("unit_of_measure") === "service") {
                        setValue("unit_of_measure", "year");
                      }
                    }}
                  />
                  Recurring Service (Periodic Renewal)
                </label>
                {isRecurring && (
                  <Badge variant="outline" className="font-mono text-xs">
                    Every {watch("billing_period_months") || "12"} month(s)
                  </Badge>
                )}
              </div>

              {isRecurring ? (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="space-y-1">
                    <Label htmlFor="billing_period_preset" className="text-xs">
                      Billing Period Preset
                    </Label>
                    <Select
                      id="billing_period_preset"
                      value={
                        ["1", "3", "6", "12", "24", "36"].includes(
                          watch("billing_period_months") || "12"
                        )
                          ? watch("billing_period_months") || "12"
                          : "custom"
                      }
                      onChange={(e) => {
                        if (e.target.value !== "custom") {
                          setValue("billing_period_months", e.target.value);
                          if (e.target.value === "12") setValue("unit_of_measure", "year");
                          if (e.target.value === "1") setValue("unit_of_measure", "month");
                        }
                      }}
                    >
                      <option value="12">12 Months (Annual / 1 Year)</option>
                      <option value="6">6 Months (Half-Yearly)</option>
                      <option value="3">3 Months (Quarterly)</option>
                      <option value="1">1 Month (Monthly)</option>
                      <option value="24">24 Months (2 Years)</option>
                      <option value="36">36 Months (3 Years)</option>
                      <option value="custom">Custom Period</option>
                    </Select>
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="billing_period_months" className="text-xs">
                      Recurring Period (Months)
                    </Label>
                    <Input
                      id="billing_period_months"
                      type="number"
                      min="1"
                      max="120"
                      step="1"
                      {...register("billing_period_months")}
                    />
                    {errors.billing_period_months && (
                      <p className="text-xs text-destructive">
                        {errors.billing_period_months.message}
                      </p>
                    )}
                  </div>
                </div>
              ) : null}
            </div>
          )}

          <div className="space-y-2.5 rounded-md border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                {isService
                  ? "Service Specifications & Links (optional)"
                  : "Product Specifications & Reference Links (optional)"}
              </Label>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 text-xs"
                onClick={() => setSpecRows((prev) => [...prev, { key: "", value: "" }])}
              >
                <Plus className="h-3.5 w-3.5" />
                Add Custom Field
              </Button>
            </div>

            <div className="flex flex-wrap gap-1.5">
              {(isService ? SERVICE_SPEC_PRESETS : PRODUCT_SPEC_PRESETS).map((preset) => {
                const alreadyAdded = specRows.some(
                  (r) => normalizeSpecKey(r.key) === normalizeSpecKey(preset.key)
                );
                return (
                  <button
                    key={preset.key}
                    type="button"
                    disabled={alreadyAdded}
                    onClick={() =>
                      setSpecRows((prev) => [...prev, { key: preset.key, value: "" }])
                    }
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors ${
                      alreadyAdded
                        ? "border-muted bg-muted/50 text-muted-foreground opacity-60"
                        : "border-border bg-background text-foreground hover:border-primary/50 hover:bg-muted/60"
                    }`}
                  >
                    <Plus className="h-3 w-3" />
                    {preset.key}
                  </button>
                );
              })}
            </div>

            {specRows.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                {isService
                  ? "Click a preset above or add custom details like Reference URL, Portal URL, Domain Name, Service Tier, SLA, or Support URL. Valid URLs render as clickable links."
                  : "Click a preset above or add specs like Reference URL, Datasheet URL, Size, Color, Weight, or Rating. Valid URLs render as clickable links."}
              </p>
            ) : (
              <div className="space-y-2">
                {specRows.map((row, idx) => {
                  const activePresets = isService
                    ? SERVICE_SPEC_PRESETS
                    : PRODUCT_SPEC_PRESETS;
                  const matchedPreset = activePresets.find(
                    (p) => normalizeSpecKey(p.key) === normalizeSpecKey(row.key)
                  );
                  const urlLikeKey = isUrlSpecKey(row.key);
                  const liveHref = extractSafeHref(row.value, row.key);
                  return (
                    <div key={idx} className="flex items-center gap-2">
                      <Input
                        className="flex-1"
                        placeholder={
                          isService
                            ? "Attribute (e.g. Domain Name, SLA, Reference URL)"
                            : "Attribute (e.g. Size, Color, Reference URL)"
                        }
                        value={row.key}
                        onChange={(e) =>
                          setSpecRows((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, key: e.target.value } : r))
                          )
                        }
                      />
                      <Input
                        className="flex-1"
                        type={urlLikeKey ? "url" : "text"}
                        placeholder={
                          matchedPreset?.placeholder ??
                          (urlLikeKey ? "https://..." : "Value")
                        }
                        value={row.value}
                        onChange={(e) =>
                          setSpecRows((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, value: e.target.value } : r))
                          )
                        }
                      />
                      {liveHref && (
                        <a
                          href={liveHref}
                          target="_blank"
                          rel="noopener noreferrer"
                          title={`Open ${liveHref}`}
                          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-input bg-background text-primary hover:bg-muted"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </a>
                      )}
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        onClick={() =>
                          setSpecRows((prev) => prev.filter((_, i) => i !== idx))
                        }
                        aria-label="Remove specification"
                      >
                        <Trash2 className="h-3.5 w-3.5 text-destructive" />
                      </Button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="description">Description</Label>
              <Textarea
                id="description"
                placeholder="Optional item description..."
                {...register("description")}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="notes">Notes (optional)</Label>
              <Textarea
                id="notes"
                placeholder="Optional internal notes..."
                {...register("notes")}
              />
            </div>
          </div>

          {!existingItem && canReceiveStock && !canReceiveFirst && !isService && (
            <p className="text-xs text-muted-foreground">
              Receive the first stock of an item with batches or expiry dates against a purchase
              order, or ask a manager.
            </p>
          )}
          {!existingItem && canReceiveFirst && !isService && (
            <div className="space-y-3 rounded-md border p-3">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="initial_quantity">Initial Stock Quantity (optional)</Label>
                  <Input
                    id="initial_quantity"
                    type="number"
                    min="0"
                    step={watch("is_serialized") ? "1" : "any"}
                    placeholder="0"
                    {...register("initial_quantity")}
                  />
                  {errors.initial_quantity && (
                    <p className="text-xs text-destructive">{errors.initial_quantity.message}</p>
                  )}
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="initial_location_id">Receiving Location</Label>
                  <LocationSelectField
                    id="initial_location_id"
                    value={watch("initial_location_id") ?? ""}
                    onChange={(val) =>
                      setValue("initial_location_id", val, { shouldDirty: true })
                    }
                    locations={locationsQuery.data ?? []}
                    emptyLabel="Default (MAIN)"
                  />
                </div>
              </div>
              {tracksBatches(batchFlags) && Number(watch("initial_quantity")) > 0 && (
                <BatchEntry
                  rows={initialBatches}
                  flags={batchFlags}
                  quantity={watch("initial_quantity") ?? ""}
                  unit={currentUnit}
                  onChange={setInitialBatches}
                />
              )}
              {watch("is_serialized") && (
                <SerialInputList
                  serials={initialSerials}
                  onChange={(nextSerials) => {
                    setInitialSerials(nextSerials);
                    if (nextSerials.length > 0) {
                      setValue("initial_quantity", String(nextSerials.length), {
                        shouldValidate: true,
                      });
                    }
                  }}
                  expectedQuantity={Number(watch("initial_quantity") || "0")}
                  helperText="Optional: scan each physical unit's S/N now (e.g. S/N:R22611030165). Quantity auto-updates per scan, or type Quantity and leave blank to auto-generate serials."
                />
              )}
            </div>
          )}

          <DialogFooter className="sm:justify-between">
            <div>
              {existingItem && (
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  onClick={() => setDeleteOpen(true)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  Delete
                </Button>
              )}
            </div>
            <div className="flex flex-col-reverse gap-2 sm:flex-row">
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              {!existingItem && (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={mutation.isPending}
                  onClick={handleSubmit((v) => mutation.mutate({ values: v, keepOpen: true }))}
                  title="Save this item and keep shared fields open to add the next model/variant"
                >
                  <Copy className="h-3.5 w-3.5" />
                  {mutation.isPending ? "Saving..." : "Save & Add Similar"}
                </Button>
              )}
              <Button type="submit" disabled={mutation.isPending}>
                {mutation.isPending
                  ? "Saving..."
                  : existingItem
                    ? "Save Changes"
                    : initialPrefill
                      ? "Save & Add Item"
                      : "Create Item"}
              </Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>

    <ItemDeleteDialog
      open={deleteOpen}
      onOpenChange={setDeleteOpen}
      item={existingItem ?? null}
      onCompleted={() => onOpenChange(false)}
    />
  </>
  );
}
