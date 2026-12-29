/**
 * Modules that the Qistarah SRS (retail / super shop) leaves out of scope for v1.
 *
 * Their backend code, data and pages are kept so they can return later; they are only
 * hidden from navigation, and their routes redirect to the dashboard. To bring a module
 * back, remove its path prefix from this list.
 */
export const HIDDEN_MODULE_PATHS: readonly string[] = [
  "/components", // assembly parts (shop products are "Goods" under Inventory)
  "/boms", // BOM / composition
  "/manufacturing", // manufacturing, assembly & disassembly
  "/modules", // custom (manufactured) modules
  "/devices", // finished goods built by manufacturing
  "/shipments", // shipments / dispatch
  "/recipients", // shipment recipients (customers live under Sales > Customers)
];

export function isHiddenModulePath(path: string | undefined): boolean {
  if (!path) return false;
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return HIDDEN_MODULE_PATHS.some(
    (prefix) => normalized === prefix || normalized.startsWith(`${prefix}/`),
  );
}
