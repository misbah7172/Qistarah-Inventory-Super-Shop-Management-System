const SPEC_ACRONYMS = new Set([
  "url",
  "uri",
  "sla",
  "ip",
  "id",
  "ssl",
  "tls",
  "api",
  "dns",
  "sku",
]);

const URL_KEY_RE = /(?:^|_)(?:url|uri|link|website|portal|homepage|docs)(?:$|_)/i;
const BARE_HOST_RE = /^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?(?:\/[^\s]*)?$/i;

export interface SpecPreset {
  key: string;
  placeholder: string;
}

export const PRODUCT_SPEC_PRESETS: SpecPreset[] = [
  { key: "Reference URL", placeholder: "https://vendor.com/product" },
  { key: "Datasheet URL", placeholder: "https://vendor.com/datasheet.pdf" },
  { key: "Size", placeholder: "e.g. 42 x 28 x 12 mm" },
  { key: "Color", placeholder: "e.g. Matte Black" },
  { key: "Weight", placeholder: "e.g. 85 g" },
  { key: "Rating", placeholder: "e.g. IP65 / 5V 2A" },
];

export const SERVICE_SPEC_PRESETS: SpecPreset[] = [
  { key: "Reference URL", placeholder: "https://provider.com/service" },
  { key: "Portal URL", placeholder: "https://panel.provider.com" },
  { key: "Domain Name", placeholder: "e.g. qistarah.tech" },
  { key: "Service Tier", placeholder: "e.g. Pro / Enterprise" },
  { key: "SLA", placeholder: "e.g. 99.9% Uptime / 4h Response" },
  { key: "Support URL", placeholder: "https://support.provider.com" },
];

export function normalizeSpecKey(key: string): string {
  return key.trim().toLowerCase().replace(/[\s-]+/g, "_");
}

export function isUrlSpecKey(key?: string | null): boolean {
  if (!key) return false;
  return URL_KEY_RE.test(normalizeSpecKey(key));
}

export function formatSpecLabel(key: string): string {
  const words = key.trim().split(/[\s_]+/).filter(Boolean);
  if (words.length === 0) return key;
  return words
    .map((word) => {
      const lower = word.toLowerCase();
      if (SPEC_ACRONYMS.has(lower)) {
        return lower.toUpperCase();
      }
      return lower.charAt(0).toUpperCase() + lower.slice(1);
    })
    .join(" ");
}

export function extractSafeHref(
  rawValue?: string | null,
  specKey?: string | null
): string | null {
  const clean = (rawValue ?? "").trim();
  if (!clean || /\s/.test(clean) || clean.includes("@")) {
    return null;
  }

  // Only allow http/https navigation targets (block javascript:, data:, file:, etc.).
  const explicitlyHttp = /^https?:\/\//i.test(clean);
  const candidate = explicitlyHttp
    ? clean
    : /^www\./i.test(clean) || (isUrlSpecKey(specKey) && BARE_HOST_RE.test(clean))
      ? `https://${clean}`
      : null;

  if (!candidate) {
    return null;
  }

  try {
    const parsed = new URL(candidate);
    if (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      parsed.hostname.includes(".")
    ) {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

export function normalizeSpecValueOnSave(rawKey: string, rawValue: string): string {
  const clean = rawValue.trim();
  if (!clean) return clean;
  if (isUrlSpecKey(rawKey) && !/^https?:\/\//i.test(clean)) {
    const safeHref = extractSafeHref(clean, rawKey);
    if (safeHref) {
      return `https://${clean}`;
    }
  }
  return clean;
}

const PRIORITY_URL_KEYS = [
  "reference_url",
  "portal_url",
  "datasheet_url",
  "support_url",
  "documentation_url",
  "website_url",
  "website",
  "url",
];

export function getPrimaryReferenceUrl(
  attributes?: Record<string, string> | null
): { label: string; href: string } | null {
  if (!attributes) return null;

  for (const key of PRIORITY_URL_KEYS) {
    const val = attributes[key];
    const href = extractSafeHref(val, key);
    if (href) {
      return { label: formatSpecLabel(key), href };
    }
  }

  for (const [k, val] of Object.entries(attributes)) {
    const href = extractSafeHref(val, k);
    if (href) {
      return { label: formatSpecLabel(k), href };
    }
  }

  return null;
}
