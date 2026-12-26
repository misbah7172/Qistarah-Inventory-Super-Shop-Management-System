import type { InventoryItem, ItemType } from "@/types/api";

function sanitizeQrField(value: string): string {
  return value.replace(/[\r\n"]+/g, " ").replace(/;/g, ",").trim();
}

/** Longest text the server looks up. */
const MAX_SCAN_LENGTH = 1024;

export function buildItemQrPayload(item: InventoryItem, barcodeValue?: string): string {
  const pairs: Array<[string, string]> = [
    ["barcode", barcodeValue?.trim() || item.sku],
    ["sku", item.sku],
    ["name", item.name],
    ["type", item.item_type],
    ["unit", item.unit_of_measure],
  ];
  if (item.brand) pairs.push(["brand", item.brand]);
  if (item.supplier) pairs.push(["supplier", item.supplier]);
  if (item.part_number) pairs.push(["part_number", item.part_number]);
  if (item.min_stock_threshold && Number(item.min_stock_threshold) > 0) {
    pairs.push(["min_stock", String(Number(item.min_stock_threshold))]);
  }
  if (item.is_recurring) {
    pairs.push(["recurring", `${item.billing_period_months ?? 12}m`]);
  }
  if (item.attributes) {
    for (const [k, v] of Object.entries(item.attributes).slice(0, 6)) {
      if (typeof v === "string" && v.trim()) {
        pairs.push([k.trim().replace(/[;=]/g, "_"), v]);
      }
    }
  }
  if (item.description && item.description.trim()) {
    pairs.push(["description", item.description.trim().slice(0, 80)]);
  }
  // Same limit as the server: the last details are left out of a long text.
  let payload = "";
  for (const [k, v] of pairs) {
    const value = sanitizeQrField(v);
    if (!value) continue;
    const part = `${payload ? ";" : ""}${k}=${value}`;
    if (payload.length + part.length > MAX_SCAN_LENGTH) break;
    payload += part;
  }
  return payload;
}

export interface QrItemPrefill {
  rawCode: string;
  barcodeValue?: string;
  sku?: string;
  name?: string;
  item_type?: ItemType;
  brand?: string;
  supplier?: string;
  part_number?: string;
  unit_of_measure?: string;
  min_stock_threshold?: string;
  initial_quantity?: string;
  description?: string;
  notes?: string;
  voltage?: string;
  frequency?: string;
  interface?: string;
  datasheet_url?: string;
  extraSpecs?: Array<{ key: string; value: string }>;
  is_recurring?: boolean;
  billing_period_months?: string;
}

const VALID_ITEM_TYPES: Record<string, ItemType> = {
  goods: "goods",
  product: "goods",
  component: "component",
  individual_component: "component",
  factory_module: "factory_module",
  "factory-made module": "factory_module",
  custom_module: "custom_module",
  "custom-made module": "custom_module",
  finished_device: "finished_device",
  device: "finished_device",
  machine: "finished_device",
  service: "service",
  services: "service",
  domain_service: "service",
  software_service: "service",
  subscription: "service",
};

export function sanitizeSku(raw: string): string {
  return raw
    .trim()
    .replace(/[\r\n\t]+/g, " ")
    .slice(0, 64)
    .trim();
}

function normalizeBarcodeCandidate(raw: string): string | undefined {
  const clean = raw.trim().replace(/[\r\n]+/g, " ");
  if (clean.length >= 2 && clean.length <= 128) {
    return clean;
  }
  return undefined;
}

function applyFieldAlias(
  target: QrItemPrefill,
  rawKey: string,
  rawValue: unknown
): boolean {
  if (rawValue === null || rawValue === undefined) return false;
  const val = String(rawValue).trim();
  if (!val) return false;

  const strippedKey = rawKey
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, "_");
  switch (strippedKey) {
    case "sku":
    case "code":
    case "item_code":
      target.sku = sanitizeSku(val);
      return true;
    case "name":
    case "title":
    case "item_name":
    case "product":
      target.name = val.slice(0, 160);
      return true;
    case "item_type":
    case "type":
    case "kind": {
      const mapped = VALID_ITEM_TYPES[val.toLowerCase()];
      if (mapped) {
        target.item_type = mapped;
        return true;
      }
      return false;
    }
    case "brand":
    case "manufacturer":
    case "mfg":
    case "maker":
      target.brand = val.slice(0, 128);
      return true;
    case "supplier":
    case "vendor":
      target.supplier = val.slice(0, 128);
      return true;
    case "part_number":
    case "partnumber":
    case "part":
    case "pn":
    case "mpn":
    case "model":
      target.part_number = val.slice(0, 128);
      return true;
    case "unit":
    case "uom":
    case "unit_of_measure":
      target.unit_of_measure = val.toLowerCase().slice(0, 24);
      return true;
    case "min_stock":
    case "min_stock_threshold":
    case "min":
      if (!Number.isNaN(Number(val)) && Number(val) >= 0) {
        target.min_stock_threshold = val;
        return true;
      }
      return false;
    case "qty":
    case "quantity":
    case "initial_quantity":
    case "stock":
    case "count":
      if (!Number.isNaN(Number(val)) && Number(val) > 0) {
        target.initial_quantity = val;
        return true;
      }
      return false;
    case "description":
    case "desc":
      target.description = val;
      return true;
    case "notes":
    case "note":
      target.notes = val;
      return true;
    case "voltage":
    case "v":
      target.voltage = val;
      return true;
    case "frequency":
    case "freq":
      target.frequency = val;
      return true;
    case "recurring":
    case "period":
    case "billing_period":
    case "billing_period_months": {
      const m = val.match(/\d+/);
      if (m) {
        target.is_recurring = true;
        target.billing_period_months = m[0];
        return true;
      }
      if (["true", "yes", "1", "annual", "yearly"].includes(val.toLowerCase())) {
        target.is_recurring = true;
        target.billing_period_months = "12";
        return true;
      }
      return false;
    }
    case "interface":
    case "bus":
      target.interface = val;
      return true;
    case "datasheet":
    case "datasheet_url":
    case "portal_url":
    case "support_url":
    case "documentation_url":
    case "website_url":
    case "website":
    case "domain_name":
    case "domain_host":
    case "service_tier":
    case "sla":
    case "size":
    case "color":
    case "weight":
    case "rating": {
      const specs = (target.extraSpecs ??= []);
      if (!specs.some((s) => s.key === strippedKey)) {
        specs.push({ key: strippedKey, value: val.slice(0, 240) });
      }
      return true;
    }
    case "reference":
    case "reference_url":
    case "reference_link":
    case "url":
      target.datasheet_url = val;
      return true;
    case "barcode":
    case "barcode_value":
    case "ean":
    case "upc":
      target.barcodeValue = normalizeBarcodeCandidate(val);
      return true;
    default:
      return false;
  }
}

export function parseQrItemPayload(
  rawCode: string,
  fallbackItemType?: ItemType
): QrItemPrefill {
  const clean = rawCode.trim();
  const result: QrItemPrefill = {
    rawCode: clean,
    item_type: fallbackItemType,
    barcodeValue: normalizeBarcodeCandidate(clean),
  };

  if (!clean) return result;

  // 1. JSON payload
  if (clean.startsWith("{") && clean.endsWith("}")) {
    try {
      const parsed: unknown = JSON.parse(clean);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        for (const [k, v] of Object.entries(parsed)) {
          applyFieldAlias(result, k, v);
        }
        if (!result.sku && result.part_number) {
          result.sku = sanitizeSku(result.part_number);
        }
        return result;
      }
    } catch {
      // Fall through to structured key-value / plain-text parsing
    }
  }

  // 2. URL payload (e.g. https://vendor.com/item?sku=ESP32&name=ESP32-S3)
  if (/^https?:\/\//i.test(clean)) {
    try {
      const url = new URL(clean);
      url.searchParams.forEach((value, key) => {
        applyFieldAlias(result, key, value);
      });
      if (!result.datasheet_url) {
        result.datasheet_url = clean;
      }
      if (!result.part_number) {
        const lastSegment = url.pathname
          .split("/")
          .filter(Boolean)
          .pop();
        if (lastSegment) {
          const decoded = decodeURIComponent(lastSegment);
          result.part_number = decoded.slice(0, 128);
          if (!result.sku) {
            result.sku = sanitizeSku(decoded);
          }
          if (!result.name) {
            result.name = decoded.slice(0, 160);
          }
        }
      }
      if (!result.sku && result.part_number) {
        result.sku = sanitizeSku(result.part_number);
      }
      return result;
    } catch {
      // Fall through
    }
  }

  // 3. Key:Value or Key=Value pairs across lines, semicolons, or braced/unquoted scanner text
  const unwrapped =
    clean.startsWith("{") && clean.endsWith("}") ? clean.slice(1, -1).trim() : clean;
  const segments = unwrapped
    .split(/[\r\n;]+|,(?=\s*[A-Za-z\u00C0-\u024F_ -]{2,24}\s*[:=])/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (
    segments.length >= 2 ||
    /^[A-Za-z\u00C0-\u024F0-9 _-]{2,24}\s*[:=]\s*.+$/.test(unwrapped)
  ) {
    let matchedCount = 0;
    const kvTemp: QrItemPrefill = { ...result };
    for (const seg of segments) {
      const match = /^([A-Za-z\u00C0-\u024F0-9 _-]{2,32}?)\s*[:=]\s*(.+)$/.exec(seg);
      if (match && applyFieldAlias(kvTemp, match[1], match[2])) {
        matchedCount += 1;
      }
    }
    if (matchedCount >= 1) {
      if (!kvTemp.sku && kvTemp.part_number) {
        kvTemp.sku = sanitizeSku(kvTemp.part_number);
      }
      return kvTemp;
    }
  }

  // 4. Plain barcode / model / SKU string
  if (!clean.includes("\n") && !clean.includes("\r")) {
    result.part_number = clean.slice(0, 128);
    result.sku = sanitizeSku(clean);
    if (clean.length <= 80) {
      result.name = clean;
    }
  } else {
    result.description = clean;
  }

  return result;
}
