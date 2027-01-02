export type RoleDataScope = "all" | "assigned" | "single";

export interface RoleSummary {
  id: string;
  code: string;
  name: string;
}

export interface RoleLimits {
  max_line_discount_pct: string | null;
  max_invoice_discount_pct: string | null;
  max_discount_amount: string | null;
}

/** Role of the signed-in user as returned by /api/auth/me. */
export interface AuthRole extends RoleSummary {
  data_scope: RoleDataScope;
  is_active: boolean;
  limits: RoleLimits;
}

export interface Role extends RoleSummary, RoleLimits {
  name_bn: string | null;
  description: string | null;
  is_system: boolean;
  is_active: boolean;
  data_scope: RoleDataScope;
  single_active_session: boolean;
  permissions: string[];
  user_count: number;
  created_at: string;
  updated_at: string;
}

export interface RoleInput {
  code?: string;
  name?: string;
  name_bn?: string | null;
  description?: string | null;
  is_active?: boolean;
  data_scope?: RoleDataScope;
  max_line_discount_pct?: string | null;
  max_invoice_discount_pct?: string | null;
  max_discount_amount?: string | null;
  single_active_session?: boolean;
  permissions?: string[];
}

export interface PermissionDef {
  code: string;
  module: string;
  action: string;
  label_en: string;
  label_bn: string;
  sensitive: boolean;
}

export interface PermissionModule {
  module: string;
  permissions: PermissionDef[];
}

export type ItemType =
  | "goods"
  | "component"
  | "factory_module"
  | "custom_module"
  | "finished_device"
  | "service";

export type ItemStatus = "active" | "discontinued" | "archived";

export type VariantAxis = "size" | "colour" | "material";

export type LocationType = "warehouse" | "rack" | "shelf" | "box";

export interface User {
  id: string;
  username: string;
  email: string;
  full_name: string;
  role: RoleSummary;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface BranchSummary {
  id: string;
  code: string;
  name: string;
  is_head_office: boolean;
}

export interface Branch extends BranchSummary {
  name_bn: string | null;
  logo_id: string | null;
  address: string | null;
  phone: string | null;
  invoice_prefix: string | null;
  vat_bin: string | null;
  price_lock: boolean;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface UserBranchAssignment {
  user_id: string;
  branch_ids: string[];
  default_branch_id: string | null;
  branches: BranchSummary[];
}

export interface AuthMeResponse {
  user: User;
  permissions: string[];
  role: AuthRole;
  /** Active branches the user may work in. */
  branches: BranchSummary[];
  default_branch_id: string | null;
  can_view_all_branches: boolean;
  /** Until the password is changed the API only allows me / change-password / logout. */
  must_change_password: boolean;
  idle_timeout_minutes: number;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface Brand {
  id: string;
  name: string;
  is_active: boolean;
  item_count: number;
}

export interface Category {
  id: string;
  name: string;
  name_bn: string | null;
  slug: string;
  parent_id: string | null;
  is_active: boolean;
  created_at: string;
}

export interface Location {
  id: string;
  code: string;
  name: string;
  location_type: LocationType;
  parent_id: string | null;
  branch_id: string;
  inventory_account_id: string | null;
  description: string | null;
  is_active: boolean;
  created_at: string;
}

/** Pack unit of an item (carton, dozen). The base unit is `unit_of_measure`. */
export interface ItemUnit {
  id: string;
  unit_code: string;
  factor_to_base: string;
  is_purchase_default: boolean;
  is_sale_default: boolean;
  is_active: boolean;
  created_at: string;
}

/**
 * A document line as typed in a pack unit; null when typed in the base unit. All other
 * quantities and prices of the line are per base unit. Send it back unchanged to keep the line.
 */
export interface UnitEntry {
  unit_code: string;
  unit_factor: string;
  quantity: string;
  /** Per pack. Purchase orders and receipts have `unit_cost` instead, transfers neither. */
  unit_price?: string;
  unit_cost?: string | null;
}

export interface InventoryItem {
  id: string;
  sku: string;
  name: string;
  name_bn: string | null;
  item_type: ItemType;
  category_id: string | null;
  category_name: string | null;
  parent_category_name: string | null;
  inventory_account_id: string | null;
  sales_account_id: string | null;
  cogs_account_id: string | null;
  expense_account_id: string | null;
  description: string | null;
  brand_id: string | null;
  brand: string | null;
  hs_code: string | null;
  /** Percent. Stored and shown only; not added to bills yet. */
  vat_rate: string;
  supplier: string | null;
  part_number: string | null;
  unit_of_measure: string;
  whole_units_only: boolean;
  units: ItemUnit[];
  /** Item number on the weighing scale; only for items sold by weight. */
  scale_code: number | null;
  /** Company default; a branch can have its own level. */
  min_stock_threshold: string;
  negative_stock_policy: "inherit" | "allow" | "block";
  unit_cost: string | null;
  /** Today's head-office retail price per base unit, VAT included. */
  selling_price: string | null;
  price_locked: boolean;
  is_serialized: boolean;
  /** Batch number / expiry date are asked for at every receipt. */
  track_batch: boolean;
  track_expiry: boolean;
  is_recurring: boolean;
  billing_period_months: number | null;
  attributes: Record<string, string>;
  status: ItemStatus;
  is_archived: boolean;
  /** Ready-to-use `<img>` paths (with the `/api` prefix). */
  image_url: string | null;
  thumb_url: string | null;
  variant_group_id: string | null;
  variant_attributes: Partial<Record<VariantAxis, string>> | null;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export interface VariantGroup {
  id: string;
  name: string;
  name_bn: string | null;
  attributes: Array<{ key: VariantAxis; values: string[] }>;
  members: InventoryItem[];
}

export interface VariantPreviewRow {
  attributes: Partial<Record<VariantAxis, string>>;
  sku: string;
  name: string;
  exists: boolean;
  existing_item_id: string | null;
}

export interface VariantPreview {
  rows: VariantPreviewRow[];
  new_count: number;
}

export interface VariantGenerateResult {
  group: VariantGroup;
  created: InventoryItem[];
}

export interface ItemWithStock extends InventoryItem {
  total_on_hand: string;
  total_reserved: string;
  /** Part of on hand; not in `total_available`. */
  total_expired: string;
  total_available: string;
  total_on_order: string;
  total_quarantined: string;
  total_stock_value: string | null;
  stock_status: "in_stock" | "low_stock" | "out_of_stock" | "archived" | "service";
  /** Level that counts in the active branch; null under "All branches". */
  effective_reorder_level: string | null;
  low_branch_count: number;
  /** Locations with stock below zero. */
  negative_location_count: number;
  /** A sale may take the item below zero (company setting and item policy together). */
  negative_stock_allowed: boolean;
}

/** An item at or below its reorder level in one branch. */
export interface LowStockRow {
  item_id: string;
  sku: string;
  name: string;
  unit_of_measure: string;
  thumb_url: string | null;
  branch_id: string;
  branch_code: string;
  branch_name: string;
  on_hand: string;
  available: string;
  reorder_level: string;
  on_order: string;
  in_transit: string;
  status: "below_zero" | "out_of_stock" | "low_stock";
}

export interface LowStockSummary {
  items: number;
  rows: number;
  out_of_stock: number;
  negative: number;
}

/** Reorder settings of an item in one branch; null = not set there. */
export interface ReorderSetting {
  item_id: string;
  sku: string;
  name: string;
  unit_of_measure: string;
  whole_units_only: boolean;
  branch_id: string;
  branch_code: string;
  branch_name: string;
  reorder_level: string | null;
  reorder_qty: string | null;
  max_level: string | null;
  default_level: string;
  effective_level: string;
  is_carried: boolean;
  available: string;
  updated_at: string | null;
}

export interface Balance {
  item_id: string;
  item_sku: string;
  item_name: string;
  item_type: ItemType;
  unit_of_measure: string;
  location_id: string;
  location_code: string;
  location_name: string;
  branch_id?: string | null;
  quantity_on_hand: string;
  quantity_reserved: string;
  quantity_expired: string;
  quantity_available: string;
  quantity_quarantined: string;
  quantity_in_transit: string;
  unit_cost: string | null;
  stock_value: string | null;
  updated_at: string;
}

export type BatchStatus = "expired" | "soon" | "ok" | "no_date";

/** Part of a line or movement in base units. */
export interface BatchQuantity {
  /** Null for a new batch of a request that is not approved yet. */
  batch_id: string | null;
  batch_no: string;
  mfg_date: string | null;
  expiry_date: string | null;
  /** "No batch (older stock)": stock from before batches were tracked. */
  is_placeholder: boolean;
  quantity: string;
}

/** A batch at one location. */
export interface BatchStock extends BatchQuantity {
  batch_id: string;
  days_left: number | null;
  status: BatchStatus;
  item_id: string;
  item_sku: string;
  item_name: string;
  unit_of_measure: string;
  location_id: string;
  location_code: string;
  location_name: string;
  branch_id: string;
  branch_code: string;
  stock_value: string | null;
  updated_at: string;
}

export interface BatchSummaryCounts {
  expired: number;
  soon: number;
  near_expiry_days: number;
}

export interface StockMovement {
  id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  location_id: string;
  location_code: string;
  branch_id?: string | null;
  quantity_delta: string;
  unit_of_measure: string;
  unit_cost: string | null;
  total_cost: string | null;
  movement_type: string;
  source_location_id: string | null;
  dest_location_id: string | null;
  reference_type: string | null;
  reference_id: string | null;
  reversed_movement_id: string | null;
  scanned_barcode: string | null;
  reason: string | null;
  performed_by: string;
  performed_by_username: string;
  created_at: string;
  batches: BatchQuantity[];
}

export interface SystemSetting {
  company_name: string;
  company_name_bn: string | null;
  print_language: PrintLanguage;
  logo_id: string | null;
  serial_prefix_custom_module: string;
  serial_prefix_finished_device: string;
  serial_prefix_factory_module: string;
  shipment_prefix: string;
  transfer_prefix?: string;
  po_prefix: string;
  default_label_size: string;
  currency_code: string;
  currency_symbol: string;
  allowed_units: string[];
  scale_barcode_formats: ScaleBarcodeFormat[];
  fiscal_year_start_month: number;
  idle_timeout_minutes: number;
  single_active_session: boolean;
  accounting_go_live_date: string | null;
  default_inventory_account_id: string | null;
  default_inventory_in_transit_account_id?: string | null;
  default_grni_account_id: string | null;
  default_ap_account_id: string | null;
  default_ar_account_id: string | null;
  default_sales_account_id: string | null;
  default_cogs_account_id: string | null;
  default_opening_equity_account_id: string | null;
  default_retained_earnings_account_id: string | null;
  default_inventory_adj_account_id: string | null;
  default_bank_account_id: string | null;
  default_ppv_account_id?: string | null;
  default_unbilled_clearing_account_id?: string | null;
  default_sni_account_id?: string | null;
  default_sales_returns_account_id?: string | null;
  default_negative_stock_account_id?: string | null;
  default_samples_account_id?: string | null;
  /** Read-only in PATCH /settings: `PUT /settings/negative-stock` changes it. */
  allow_negative_stock: boolean;
  /** Sales before this time count for the day before; "HH:MM:SS". */
  shop_day_ends_at: string;
  /** Days after the sale in which goods come back; null = no limit. */
  return_days: number | null;
  /** Warn this many days before the expiry date. */
  near_expiry_days: number;
  quotation_prefix?: string;
  invoice_prefix?: string;
  customer_payment_prefix?: string;
  sales_return_prefix?: string;
  updated_at: string;
}

export type AccountType =
  | "asset"
  | "liability"
  | "equity"
  | "income"
  | "cogs"
  | "expense";

export type AccountSubtype =
  | "cash_bank"
  | "accounts_receivable"
  | "inventory"
  | "inventory_in_transit"
  | "other_current_asset"
  | "fixed_asset"
  | "accumulated_depreciation"
  | "accounts_payable"
  | "grni"
  | "other_current_liability"
  | "opening_balance_equity"
  | "retained_earnings"
  | "owner_equity"
  | "sales_revenue"
  | "other_income"
  | "cogs"
  | "inventory_adjustment"
  | "prepaid_unreceived"
  | "shipped_not_invoiced"
  | "purchase_price_variance"
  | "sales_returns"
  | "operating_expense"
  | "bank_charges"
  | "depreciation_expense"
  | "vendor_advance";

export interface Account {
  id: string;
  code: string;
  name: string;
  account_type: AccountType;
  account_subtype: AccountSubtype;
  normal_balance: "debit" | "credit";
  parent_id: string | null;
  description: string | null;
  current_balance: string;
  is_system: boolean;
  is_active: boolean;
  /** Set for the cash drawer of a counter. */
  counter_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface AccountingPeriod {
  id: string;
  fiscal_year_id: string;
  period_number: number;
  name: string;
  start_date: string;
  end_date: string;
  status: "open" | "closed";
  closed_by: string | null;
  closed_at: string | null;
}

export interface FiscalYear {
  id: string;
  name: string;
  start_date: string;
  end_date: string;
  status: "open" | "closed";
  closed_by: string | null;
  closed_at: string | null;
  periods: AccountingPeriod[];
}

export interface JournalLine {
  id: string;
  line_no: number;
  account_id: string;
  account_code: string;
  account_name: string;
  account_type: string;
  recipient_id: string | null;
  location_id: string | null;
  item_id: string | null;
  branch_id?: string | null;
  description: string | null;
  debit: string;
  credit: string;
}

export interface JournalEntry {
  id: string;
  entry_number: string;
  entry_date: string;
  branch_id?: string | null;
  period_id: string;
  period_name: string;
  status: "draft" | "posted" | "reversed";
  source_type: string;
  source_id: string;
  source_reference: string | null;
  reversed_entry_id: string | null;
  is_opening: boolean;
  memo: string;
  /** Lines of branches outside the active scope are omitted (count + debit total). */
  hidden_lines_count?: number;
  hidden_total?: string;
  total_debit: string;
  total_credit: string;
  created_by: string;
  created_by_username: string;
  posted_by: string | null;
  posted_by_username: string | null;
  posted_at: string | null;
  created_at: string;
  lines: JournalLine[];
}

export interface GlReconciliation {
  is_balanced: boolean;
  total_posted_debits: string;
  total_posted_credits: string;
  /** Branches whose posted lines do not balance (must be empty). */
  branch_imbalances?: Array<{
    branch_id: string;
    branch_code: string;
    total_debits: string;
    total_credits: string;
    difference: string;
  }>;
  /** Cash drawers whose balance is not that of their open drawer (must be empty). */
  drawer_discrepancies?: Array<{ account_id: string; account_code: string; difference: string }>;
  accounts_reconciled: boolean;
  account_discrepancies: Array<{
    account_id: string;
    account_code: string;
    account_name: string;
    projected_balance: string;
    ledger_balance: string;
    difference: string;
  }>;
  inventory_subledger_value: string;
  inventory_gl_balance: string;
  inventory_gl_variance: string;
}

export interface OpeningImportBatch {
  id: string;
  batch_code: string;
  import_type: "products" | "barcodes" | "opening_stock" | "opening_accounts";
  file_name: string | null;
  as_of_date: string | null;
  row_count: number;
  total_value: string;
  journal_entry_id: string | null;
  journal_entry_number: string | null;
  summary: Record<string, unknown>;
  imported_by: string;
  imported_by_username: string;
  created_at: string;
  /** Null: products and barcodes (all branches), or stock of several branches. */
  branch_id: string | null;
  undone_at: string | null;
  undone_by_username: string | null;
  undo_reason: string | null;
  undo_journal_entry_id: string | null;
  undo_journal_entry_number: string | null;
}

export interface ImportProblem {
  /** Row number in the spreadsheet; null = the whole file. */
  row: number | null;
  column: string | null;
  /** Product, or account code. */
  sku: string | null;
  value: string | null;
  message: string;
}

/** What an import would do. Nothing was saved. */
export interface ImportCheck {
  rows: number;
  problem_count: number;
  /** The first 1,000 of each. */
  problems: ImportProblem[];
  warning_count: number;
  warnings: ImportProblem[];
  notes: string[];
  needs_date_order: boolean;
  total_value: string | null;
  warehouses: { warehouse_code: string; branch_code: string; rows: number; value: string }[];
}

export interface ReorderImportResult {
  rows: number;
  changed: number;
}

export interface AuditLog {
  id: string;
  actor_id: string | null;
  actor_username: string | null;
  action: string;
  entity_type: string;
  entity_id: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface DashboardSummary {
  stock: { products: number; units_available: string; stock_value: string | null };
  money: {
    is_company: boolean;
    total: string;
    cash: string;
    mobile: string;
    bank: string;
  } | null;
  sales_today: { day: string; invoices: number; total: string; returns: string } | null;
  debts: { customers_owe: string; we_owe: string } | null;
  open_purchase_orders: number | null;
}

export interface ReconciliationResponse {
  is_reconciled: boolean;
  checked_pairs: number;
  discrepancies: Array<{
    item_id: string;
    item_sku: string;
    item_name: string;
    unit_of_measure: string;
    location_id: string;
    location_code: string;
    balance_on_hand: string;
    ledger_sum: string;
    difference: string;
  }>;
  batch_discrepancies: Array<{
    check: "balance" | "entries" | "movement";
    item_id: string;
    item_sku: string;
    location_id: string;
    location_code: string;
    batch_no: string | null;
    movement_id: string | null;
    expected: string;
    actual: string;
  }>;
  value: { stock_value: string; ledger_value: string; difference: string } | null;
}

export interface BomLine {
  id: string;
  child_item_id: string;
  child_sku: string;
  child_name: string;
  child_item_type: ItemType;
  child_unit_of_measure: string;
  quantity_per_unit: string;
  child_unit_cost: string | null;
  line_cost: string | null;
  notes: string | null;
}

export interface BomHeader {
  id: string;
  output_item_id: string;
  output_sku: string;
  output_name: string;
  output_item_type: ItemType;
  version: number;
  is_active: boolean;
  estimated_unit_cost: string | null;
  notes: string | null;
  created_by: string;
  created_at: string;
  lines: BomLine[];
}

export interface BomTreeNode {
  item_id: string;
  sku: string;
  name: string;
  item_type: ItemType;
  unit_of_measure: string;
  quantity_per_parent: string;
  cumulative_quantity: string;
  unit_cost: string | null;
  line_cost: string | null;
  is_informational: boolean;
  children: BomTreeNode[];
}

export interface FactoryCompositionLine {
  id: string;
  factory_module_item_id: string;
  component_item_id: string;
  component_sku: string;
  component_name: string;
  component_unit_of_measure: string;
  quantity_per_module: string;
  notes: string | null;
}

export interface ComponentAccounting {
  item_id: string;
  sku: string;
  name: string;
  item_type: ItemType;
  unit_of_measure: string;
  loose_on_hand: string;
  loose_available: string;
  embedded_in_custom_modules: string;
  embedded_in_finished_devices: string;
  informational_in_factory_modules: string;
  total_accounted: string;
  sources: Array<{
    container_item_id: string;
    container_sku: string;
    container_name: string;
    container_type: ItemType;
    container_on_hand_qty: string;
    embedded_component_qty: string;
    is_informational: boolean;
  }>;
}

export interface AssemblyRequirementLine {
  child_item_id: string;
  child_sku: string;
  child_name: string;
  child_item_type: ItemType;
  unit_of_measure: string;
  is_serialized: boolean;
  quantity_per_unit: string;
  required_quantity: string;
  available_loose_quantity: string;
  remaining_after: string;
  shortage_quantity: string;
  unit_cost: string | null;
  line_cost: string | null;
  available_serials: string[];
}

export interface AssemblyPreview {
  output_item_id: string;
  output_sku: string;
  output_name: string;
  output_item_type: ItemType;
  bom_id: string;
  bom_version: number;
  location_id: string;
  location_code: string;
  quantity: number;
  can_execute: boolean;
  estimated_unit_cost: string | null;
  estimated_total_cost: string | null;
  errors: string[];
  requirements: AssemblyRequirementLine[];
}

export interface SerialUnit {
  id: string;
  serial_number: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  item_type: ItemType;
  batch_id: string | null;
  batch_code: string | null;
  current_location_id: string | null;
  location_code: string | null;
  status: string;
  barcode_value: string | null;
  parent_serial_number?: string | null;
  parent_item_sku?: string | null;
  parent_item_name?: string | null;
  root_machine_serial?: string | null;
  root_machine_sku?: string | null;
  root_machine_name?: string | null;
  child_count?: number;
  notes: string | null;
  created_at: string;
}

export interface AssemblyConsumption {
  id: string;
  consumed_item_id: string;
  consumed_sku: string;
  consumed_name: string;
  consumed_item_type: ItemType;
  quantity_consumed: string;
  consumed_serial_id: string | null;
  consumed_serial_number: string | null;
}

export interface AssemblyBatch {
  id: string;
  batch_code: string;
  batch_type: ItemType;
  output_item_id: string;
  output_sku: string;
  output_name: string;
  bom_id: string | null;
  bom_snapshot: Record<string, unknown>;
  output_quantity: string;
  unit_cost: string | null;
  total_cost: string | null;
  location_id: string;
  location_code: string;
  status: string;
  notes: string | null;
  performed_by: string;
  performed_by_username: string;
  created_at: string;
  consumptions: AssemblyConsumption[];
  output_serials: SerialUnit[];
}

export interface GenealogyChildNode {
  item_id: string;
  sku: string;
  name: string;
  item_type: ItemType;
  quantity: string;
  serial_number: string | null;
  status: string | null;
  children: GenealogyChildNode[];
}

export interface SerialParentRef {
  serial_number: string;
  item_sku: string;
  item_name: string;
  item_type: ItemType;
  status: string;
}

export interface SerialDetail extends SerialUnit {
  parent_serials: string[];
  parent_chain?: SerialParentRef[];
  child_tree: GenealogyChildNode[];
  shipment_history: Array<Record<string, unknown>>;
}

export type BarcodeKind = "manufacturer" | "internal" | "legacy";

export interface BarcodeRecord {
  id: string;
  barcode_value: string;
  symbology: string;
  entity_type: string;
  item_id: string | null;
  serial_unit_id: string | null;
  kind: BarcodeKind | null;
  /** Pack unit the code is on; null = one base unit. */
  item_unit_id: string | null;
  unit_code: string | null;
  unit_factor: string | null;
  is_primary: boolean;
  qr_payload?: string | null;
  is_active: boolean;
  created_at: string;
}

export interface BarcodeResolveResponse {
  /** "invalid": a scale label that cannot be used; `message` says why. */
  status: "matched" | "unknown" | "invalid";
  barcode_value: string;
  entity_type: "item" | "serial_unit" | "shipment" | null;
  symbology: string | null;
  /** Without items:read there is no stock, supplier or other detail. */
  item: ItemWithStock | null;
  serial: SerialDetail | null;
  shipment: Record<string, unknown> | null;
  source: "barcode" | "serial" | "sku" | "scale" | null;
  message: string | null;
  /** Unit the code is on, and how many of it one scan means (the weight on a scale label). */
  unit: { unit_code: string; unit_factor: string; is_active: boolean } | null;
  quantity: string | null;
  /** Only for scale labels that show a price. */
  unit_price: string | null;
  label_total: string | null;
}

/** Text of a price label. */
export interface LabelData {
  item_id: string;
  item_unit_id: string | null;
  sku: string;
  name: string;
  name_bn: string | null;
  base_unit: string;
  /** False: sold by weight or measure, the price is per base unit. */
  whole_units_only: boolean;
  unit_code: string;
  unit_factor: string;
  barcode_value: string | null;
  symbology: string | null;
  /** Today's retail price of one unit, incl. VAT. */
  price: string | null;
}

export interface ScaleBarcodeFormat {
  prefix: string;
  item_digits: number;
  value_type: "weight" | "price";
  value_digits: number;
  divisor: number;
  verify_check_digit: boolean;
}

export type RecipientType = "vendor" | "customer" | "partner";

export type ShipmentStatus =
  | "draft"
  | "prepared"
  | "dispatched"
  | "in_transit"
  | "out_for_delivery"
  | "delivered"
  | "delivery_failed"
  | "returned"
  | "cancelled";

export type ReturnCondition =
  | "good_condition"
  | "needs_inspection"
  | "damaged"
  | "defective";

export interface RecipientAddress {
  id: string;
  recipient_id: string;
  label: string;
  address_line: string;
  city: string;
  district_state: string | null;
  postal_code: string | null;
  country: string;
  is_default: boolean;
  is_archived: boolean;
  created_at: string;
}

export interface Recipient {
  id: string;
  recipient_type: RecipientType;
  name: string;
  company_name: string | null;
  contact_person: string | null;
  phone: string | null;
  email: string | null;
  tax_number: string | null;
  payment_terms_days: number;
  credit_limit: string | null;
  default_currency: string;
  /** Price group; null = retail. */
  price_tier_id: string | null;
  notes: string | null;
  is_archived: boolean;
  created_at: string;
  addresses: RecipientAddress[];
}

export interface ShipmentSerialOut {
  serial_unit_id: string;
  serial_number: string;
  barcode_value: string | null;
  batch_code: string | null;
  status: string;
}

export interface ShipmentItemOut {
  id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  item_type: ItemType;
  unit_of_measure: string;
  is_serialized: boolean;
  quantity: string;
  unit_cost: string | null;
  unit_price: string | null;
  line_total: string | null;
  notes: string | null;
  serials: ShipmentSerialOut[];
}

export interface ShipmentTrackingEvent {
  id: string;
  previous_status: string | null;
  new_status: string;
  location: string | null;
  description: string | null;
  updated_by: string;
  updated_by_username: string;
  created_at: string;
}

export interface ShipmentReturnItemOut {
  id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  serial_unit_id: string | null;
  serial_number: string | null;
  quantity: string;
  condition: ReturnCondition;
  disposition_status: string;
  inspected_by: string | null;
  inspected_at: string | null;
  notes: string | null;
}

export interface ShipmentReturnOut {
  id: string;
  shipment_id: string;
  return_code: string;
  reason: string;
  notes: string | null;
  processed_by: string;
  created_at: string;
  items: ShipmentReturnItemOut[];
}

export interface ShipmentSummary {
  id: string;
  shipment_code: string;
  recipient_id: string | null;
  source_location_id: string;
  source_location_code: string;
  status: ShipmentStatus;
  snap_recipient_name: string;
  snap_company_name: string | null;
  snap_city: string;
  snap_country: string;
  courier_name: string | null;
  tracking_number: string | null;
  current_location: string | null;
  shipment_date: string | null;
  expected_delivery_date: string | null;
  actual_delivery_date: string | null;
  total_quantity: string;
  total_cogs: string | null;
  total_price: string | null;
  journal_entry_id?: string | null;
  invoice_id?: string | null;
  created_at: string;
}

export interface ShipmentDetail extends ShipmentSummary {
  snap_contact_person: string | null;
  snap_phone: string | null;
  snap_email: string | null;
  snap_address_line: string;
  snap_district_state: string | null;
  snap_postal_code: string | null;
  origin_address: string;
  notes: string | null;
  created_by: string;
  confirmed_by: string | null;
  confirmed_at: string | null;
  dispatched_by: string | null;
  dispatched_at: string | null;
  items: ShipmentItemOut[];
  tracking_events: ShipmentTrackingEvent[];
  returns: ShipmentReturnOut[];
}

export interface ShipmentScanResolveResponse {
  scan_kind: "serial_unit" | "item" | "shipment" | "unknown";
  barcode_value: string;
  eligible_for_shipment: boolean;
  message: string;
  item_id: string | null;
  item_sku: string | null;
  item_name: string | null;
  item_type: ItemType | null;
  is_serialized: boolean | null;
  serial_number: string | null;
  available_quantity: string | null;
  /** Base units one scan means: 12 for a carton of 12. */
  quantity: string | null;
  shipment: ShipmentDetail | null;
}

export interface ShipmentLabelData {
  company_name: string;
  shipment_code: string;
  recipient_name: string;
  company_name_recipient: string | null;
  delivery_address: string;
  contact_number: string | null;
  courier_name: string | null;
  tracking_number: string | null;
  shipment_barcode: string;
}

export type PurchaseOrderStatus =
  | "draft"
  | "ordered"
  | "partially_received"
  | "received"
  | "cancelled";

export interface PurchaseOrderItemOut {
  id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  item_type: ItemType;
  unit_of_measure: string;
  whole_units_only: boolean;
  is_serialized: boolean;
  track_batch: boolean;
  track_expiry: boolean;
  quantity_ordered: string;
  quantity_received: string;
  quantity_remaining: string;
  quantity_billed: string;
  quantity_returned: string;
  quantity_unbilled: string;
  unit_cost: string | null;
  line_total: string | null;
  entry: UnitEntry | null;
  notes: string | null;
}

export interface PurchaseOrderReceiptLineOut {
  id: string;
  po_item_id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  stock_movement_id: string | null;
  quantity_received: string;
  quantity_billed: string;
  quantity_returned: string;
  quantity_unbilled: string;
  quantity_returnable: string;
  unit_cost: string | null;
  line_cost: string | null;
  entry: UnitEntry | null;
  batches: BatchQuantity[];
}

export interface PurchaseOrderReceiptOut {
  id: string;
  branch_id: string | null;
  receipt_number: string;
  location_id: string;
  location_code: string;
  receipt_date: string;
  supplier_invoice_ref: string | null;
  notes: string | null;
  journal_entry_id: string | null;
  over_received_approved_by: string | null;
  over_received_approved_by_username: string | null;
  over_receive_reason: string | null;
  received_by: string;
  received_by_username: string;
  created_at: string;
  lines: PurchaseOrderReceiptLineOut[];
}

export interface PurchaseOrderSummary {
  id: string;
  branch_id: string | null;
  branch_code: string;
  po_number: string;
  vendor_id: string | null;
  supplier_name: string;
  destination_location_id: string;
  destination_location_code: string;
  status: PurchaseOrderStatus;
  order_date: string | null;
  expected_date: string | null;
  supplier_ref: string | null;
  total_ordered_qty: string;
  total_received_qty: string;
  total_cost: string | null;
  created_at: string;
  /** Settlement position: null without `costs:read` (the PO total can be derived from it). */
  advance_paid: string | null;
  advance_refunded: string | null;
  advance_applied: string | null;
  advance_available: string | null;
  /** Paid or credited on the PO's posted bills (includes advances applied to them). */
  bills_settled: string | null;
  /** PO total minus unused advances and everything paid/credited on its bills. */
  amount_due: string | null;
}

export interface PurchaseOrderDetail extends PurchaseOrderSummary {
  notes: string | null;
  created_by: string;
  created_by_username: string;
  ordered_by: string | null;
  ordered_at: string | null;
  items: PurchaseOrderItemOut[];
  receipts: PurchaseOrderReceiptOut[];
  advances: VendorAdvance[];
}

export type VendorAdvanceStatus = "open" | "settled" | "reversed";

export interface VendorAdvanceInput {
  amount: string;
  advance_date?: string | null;
  payment_account_id?: string | null;
  payment_method?: PaymentMethod;
  reference_number?: string | null;
  notes?: string | null;
}

export interface VendorAdvanceApplication {
  id: string;
  advance_id: string;
  advance_number: string;
  bill_id: string;
  bill_number: string;
  application_date: string;
  /** Null without `costs:read`. */
  amount: string | null;
  is_reversed: boolean;
  journal_entry_id: string;
  reversal_journal_entry_id: string | null;
  created_by_username: string;
  created_at: string;
}

export interface VendorAdvance {
  id: string;
  branch_id: string | null;
  branch_code: string;
  advance_number: string;
  vendor_id: string;
  vendor_name: string;
  purchase_order_id: string;
  po_number: string;
  advance_date: string;
  payment_account_id: string;
  payment_account_name: string;
  payment_method: PaymentMethod;
  reference_number: string | null;
  notes: string | null;
  /** Advance amounts are null without `costs:read` (they reveal the PO total). */
  amount: string | null;
  amount_applied: string | null;
  amount_refunded: string | null;
  amount_available: string | null;
  status: VendorAdvanceStatus;
  journal_entry_id: string;
  refund_date: string | null;
  refund_account_name: string | null;
  refund_journal_entry_id: string | null;
  refund_reference: string | null;
  reversal_journal_entry_id: string | null;
  reversal_reason: string | null;
  reversed_at: string | null;
  created_by_username: string;
  created_at: string;
  applications: VendorAdvanceApplication[];
}

export interface ReorderSuggestion {
  item_id: string;
  sku: string;
  name: string;
  item_type: ItemType;
  supplier: string | null;
  unit_of_measure: string;
  available_loose: string;
  on_order: string;
  branch_id: string;
  branch_code: string;
  branch_name: string;
  in_transit: string;
  /** On draft orders: shown, not counted as coming. */
  in_draft: string;
  projected: string;
  min_stock_threshold: string;
  reorder_level: string;
  max_level: string | null;
  suggested_order_qty: string;
  /** The pack the item is bought in; null = the base unit. */
  unit_code: string | null;
  unit_factor: string | null;
  packs: string | null;
  over_max: boolean;
  unit_cost: string | null;
  estimated_cost: string | null;
}

export interface ItemSuggestions {
  brands: string[];
  suppliers: string[];
}

export type StockAdjustmentStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "cancelled"
  | "reversed";

export type StockAdjustmentReason =
  | "cycle_count"
  | "damaged"
  | "defect_scrap"
  | "found_stock"
  | "shrinkage"
  | "entry_correction"
  | "internal_use"
  | "expiry"
  | "loss"
  | "sample";

export interface StockAdjustmentReasonInfo {
  reason: StockAdjustmentReason;
  /** The reason cannot be used to add stock. */
  decrease_only: boolean;
  account_id: string | null;
  account_code: string | null;
  account_name: string | null;
}

export interface StockAdjustmentLine {
  id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  unit_of_measure: string;
  is_serialized: boolean;
  system_qty_snapshot: string;
  counted_qty: string | null;
  direction: "increase" | "decrease" | "defect_scrap";
  quantity: string;
  unit_cost_snapshot: string | null;
  line_cost_impact: string | null;
  serial_numbers: string[];
  tracks_batches: boolean;
  batches: BatchQuantity[];
  movement_id: string | null;
}

export interface StockAdjustment {
  id: string;
  reference_code: string;
  location_id: string;
  location_code: string;
  location_name: string;
  branch_id?: string | null;
  reason_category: StockAdjustmentReason;
  reason_notes: string;
  status: StockAdjustmentStatus;
  total_cost_impact: string | null;
  requested_by: string;
  requested_by_username: string;
  requested_at: string;
  approved_by: string | null;
  approved_by_username: string | null;
  approved_at: string | null;
  rejected_by: string | null;
  rejected_by_username: string | null;
  rejected_at: string | null;
  decision_notes: string | null;
  offset_account_id?: string | null;
  offset_account_code?: string | null;
  offset_account_name?: string | null;
  journal_entry_id?: string | null;
  reversal_journal_entry_id?: string | null;
  reversed_by?: string | null;
  reversed_by_username?: string | null;
  reversed_at?: string | null;
  reversal_reason?: string | null;
  /** Set when a stock take made it. The list then has only `line_count`, not the lines. */
  stock_count_id: string | null;
  stock_count_number: string | null;
  line_count: number;
  /** Value of the lines that lose stock. */
  loss_value: string | null;
  lines: StockAdjustmentLine[];
}

export type StockCountStatus = "counting" | "submitted" | "posted" | "cancelled";
export type StockCountScope = "all" | "categories" | "chosen";

export interface StockCountProgress {
  listed: number;
  counted: number;
  not_counted: number;
  recount: number;
  left_out: number;
}

export interface StockCount {
  id: string;
  number: string;
  status: StockCountStatus;
  branch_id: string;
  branch_code: string;
  location_id: string;
  location_code: string;
  location_name: string;
  scope_kind: StockCountScope;
  is_blind: boolean;
  notes: string | null;
  revision: number;
  created_by: string;
  created_by_username: string;
  created_at: string;
  submitted_by_username: string | null;
  submitted_at: string | null;
  approved_by_username: string | null;
  approved_at: string | null;
  cancelled_by_username: string | null;
  cancelled_at: string | null;
  cancel_reason: string | null;
  decision_notes: string | null;
  stock_adjustment_id: string | null;
  adjustment_code: string | null;
  adjustment_status: StockAdjustmentStatus | null;
  progress: StockCountProgress;
}

export interface StockCountDetail extends StockCount {
  category_names: string[];
  /** Items with serial numbers at the location; they are not part of the count. */
  serial_items: number;
  /** This user submitted the count or entered something that is still valid. */
  worked_on: boolean;
}

export interface CountLine {
  item_id: string;
  sku: string;
  name: string;
  name_bn: string | null;
  category_name: string | null;
  unit_of_measure: string;
  whole_units_only: boolean;
  track_batch: boolean;
  track_expiry: boolean;
  is_found: boolean;
  counted_qty: string | null;
  counted_at: string | null;
  needs_recount: boolean;
  left_out: boolean;
  /** Only sent for a count that shows the system quantity. */
  on_hand?: string;
}

export interface CountBatch {
  batch_id: string | null;
  batch_no: string;
  mfg_date: string | null;
  expiry_date: string | null;
  is_placeholder: boolean;
}

export interface CountEntry {
  id: string;
  quantity: string;
  entry: UnitEntry | null;
  batch: CountBatch | null;
  source: string;
  started_at: string;
  counted_at: string;
  counted_by_username: string;
  is_mine: boolean;
  voided_at: string | null;
  void_reason: string | null;
}

export interface CountItem extends CountLine {
  on_list: boolean;
  units: { unit_code: string; unit_factor: string }[];
  batches: CountBatch[];
  entries: CountEntry[];
}

export interface CountScanResult {
  status: "matched" | "unknown" | "refused";
  message: string | null;
  unit_code: string | null;
  unit_factor: string | null;
  quantity: string | null;
  item: CountItem | null;
}

export interface CountSheet {
  number: string;
  location_code: string;
  location_name: string;
  rows: {
    sku: string;
    name: string;
    name_bn: string | null;
    category_name: string | null;
    unit_of_measure: string;
    tracks_batches: boolean;
    batches: CountBatch[];
  }[];
}

export interface CountProblem {
  item_id: string;
  sku: string;
  name: string;
  code: string;
  message: string;
  batches: CountBatch[];
}

export interface CountReviewLine {
  item_id: string;
  sku: string;
  name: string;
  name_bn: string | null;
  category_name: string | null;
  unit_of_measure: string;
  is_found: boolean;
  left_out: boolean;
  left_out_reason: string | null;
  counted: string | null;
  expected: string | null;
  difference: string | null;
  moved_after: string;
  moved_after_count: number;
  movements: {
    created_at: string;
    movement_type: string;
    reference_id: string | null;
    quantity_delta: string;
  }[];
  in_transit: string;
  unit_cost: string | null;
  cost_value: string | null;
  batches: (CountBatch & { expected: string; counted: string; difference: string })[];
  moves: { from_batch_no: string; to_batch_no: string; quantity: string; later: boolean }[];
  counted_by: string[];
  counted_at: string | null;
  /** Entries that were taken back, replaced or sent back. */
  voided_count: number;
  voided: {
    quantity: string;
    batch_no: string | null;
    counted_by: string;
    counted_at: string;
    voided_by: string;
    voided_at: string;
    reason: string;
  }[];
  problems: string[];
  warnings: string[];
}

export interface CountReview extends PaginatedResponse<CountReviewLine> {
  count: StockCountDetail;
  totals: {
    differences: number;
    losses: number;
    gains: number;
    batch_changes: number;
    moved_after: number;
    not_counted: number;
    left_out: number;
    problems: number;
    loss_value: string | null;
    gain_value: string | null;
    net_value: string | null;
    uncounted_value: string | null;
  };
  archived: { item_id: string; sku: string; name: string }[];
  needs_batch_correct: boolean;
}

export type StockTransferStatus =
  | "draft"
  | "in_transit"
  | "partially_received"
  | "received"
  | "shortfall_closed"
  | "cancelled";

export interface StockTransferLineOut {
  id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  unit_of_measure: string;
  is_serialized: boolean;
  quantity_requested: string;
  quantity_dispatched: string;
  quantity_received: string;
  quantity_shortfall: string;
  quantity_remaining: string;
  entry: UnitEntry | null;
  unit_cost: string | null;
  line_dispatched_value: string | null;
  requested_serials: string[];
  dispatched_serials: string[];
  received_serials: string[];
  shortfall_serials: string[];
  tracks_batches: boolean;
  /** Dispatched; on a draft the chosen ones (none = the system chooses). */
  batches: BatchQuantity[];
  /** On the way, or lost when the shortfall was closed. */
  batches_remaining: BatchQuantity[];
  dispatch_movement_id: string | null;
}

export interface StockTransferReceiptLineOut {
  id: string;
  transfer_line_id: string;
  item_id: string;
  item_sku: string;
  item_name: string;
  quantity_received: string;
  unit_of_measure: string;
  entry: UnitEntry | null;
  unit_cost: string | null;
  received_serials: string[];
  batches: BatchQuantity[];
  stock_movement_id: string | null;
}

export interface StockTransferReceiptOut {
  id: string;
  receipt_number: string;
  received_date: string;
  received_by: string;
  received_by_username: string;
  notes: string | null;
  journal_entry_id: string | null;
  created_at: string;
  lines: StockTransferReceiptLineOut[];
}

export interface StockTransferOut {
  id: string;
  transfer_number: string;
  source_location_id: string;
  source_location_code: string;
  source_location_name: string;
  dest_location_id: string;
  dest_location_code: string;
  dest_location_name: string;
  source_branch_id: string | null;
  source_branch_code: string;
  source_branch_name: string;
  dest_branch_id: string | null;
  dest_branch_code: string;
  dest_branch_name: string;
  status: StockTransferStatus;
  transfer_date: string;
  notes: string | null;
  shortfall_reason: string | null;
  cancel_reason: string | null;
  total_dispatched_value: string | null;
  total_received_value: string | null;
  total_shortfall_value: string | null;
  dispatch_journal_entry_id: string | null;
  shortfall_journal_entry_id: string | null;
  cancel_journal_entry_id: string | null;
  created_by: string;
  created_by_username: string;
  dispatched_by: string | null;
  dispatched_by_username: string | null;
  dispatched_at: string | null;
  shortfall_closed_by: string | null;
  shortfall_closed_by_username: string | null;
  shortfall_closed_at: string | null;
  cancelled_by: string | null;
  cancelled_by_username: string | null;
  cancelled_at: string | null;
  created_at: string;
  updated_at: string;
  lines: StockTransferLineOut[];
  receipts: StockTransferReceiptOut[];
}

/** Any active location of any active branch: a valid inter-branch transfer destination. */
export interface TransferDestinationOut {
  id: string;
  code: string;
  name: string;
  location_type: string;
  branch_id: string;
  branch_code: string;
  branch_name: string;
}

export interface TransferReconciliationOut {
  is_reconciled: boolean;
  in_transit_gl_balance: string | null;
  in_transit_subledger_value: string | null;
  gl_variance: string | null;
  interbranch_clearing_total: string | null;
  interbranch_clearing_by_branch: Record<string, string> | null;
  quantity_discrepancies: Array<{
    item_id: string;
    item_sku: string;
    location_id: string;
    location_code: string;
    balance_in_transit: string;
    open_transfers_qty: string;
    difference: string;
  }>;
}

export interface VendorSummary {
  recipient: Recipient;
  open_bill_count: number;
  total_billed: string;
  total_paid: string;
  total_credited: string;
  open_ap_balance: string;
  open_advance_balance: string;
}

export type VendorBillStatus =
  | "draft"
  | "posted"
  | "partially_paid"
  | "paid"
  | "reversed";

export type PaymentMethod = "bank_transfer" | "cash" | "cheque" | "card" | "other";

export interface VendorBillLineOut {
  id: string;
  line_no: number;
  po_receipt_line_id: string | null;
  po_item_id: string | null;
  item_id: string | null;
  item_sku: string | null;
  item_name: string | null;
  account_id: string | null;
  account_code: string | null;
  account_name: string | null;
  description: string;
  quantity: string;
  unit_price: string;
  line_total: string;
  unit_of_measure: string | null;
  entry: UnitEntry | null;
  matched_receipt_qty: string;
  unreceived_excess_qty: string;
  qty_discrepancy: boolean;
  price_discrepancy: boolean;
  expected_unit_cost: string | null;
  price_variance_amount: string | null;
  inventory_reval_amount: string | null;
  ppv_amount: string | null;
}

export interface VendorBillSummary {
  id: string;
  branch_id: string | null;
  branch_code: string;
  bill_number: string;
  vendor_id: string;
  vendor_name: string;
  purchase_order_id: string | null;
  po_number: string | null;
  vendor_invoice_number: string | null;
  bill_date: string;
  due_date: string;
  status: VendorBillStatus;
  subtotal: string;
  total: string;
  amount_paid: string;
  amount_credited: string;
  balance_due: string;
  has_discrepancy: boolean;
  discrepancy_notes: string | null;
  journal_entry_id: string | null;
  created_at: string;
}

export interface VendorBillDetail extends VendorBillSummary {
  discrepancy_approved_by: string | null;
  discrepancy_override_reason: string | null;
  reversal_journal_entry_id: string | null;
  reversed_by: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  notes: string | null;
  created_by: string;
  created_by_username: string;
  posted_by: string | null;
  posted_by_username: string | null;
  posted_at: string | null;
  lines: VendorBillLineOut[];
  advance_applications: VendorAdvanceApplication[];
}

export interface VendorPaymentAllocationOut {
  id: string;
  bill_id: string;
  bill_number: string;
  amount_applied: string;
}

export interface VendorPaymentOut {
  id: string;
  branch_id: string | null;
  branch_code: string;
  payment_number: string;
  vendor_id: string;
  vendor_name: string;
  payment_date: string;
  payment_account_id: string;
  payment_account_code: string;
  payment_account_name: string;
  payment_method: string;
  reference_number: string | null;
  total_amount: string;
  status: string;
  notes: string | null;
  journal_entry_id: string;
  reversal_journal_entry_id: string | null;
  reversed_by: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  created_by: string;
  created_by_username: string;
  created_at: string;
  allocations: VendorPaymentAllocationOut[];
}

export interface ExpenseLineOut {
  id: string;
  line_no: number;
  account_id: string;
  account_code: string;
  account_name: string;
  location_id: string | null;
  location_code: string | null;
  description: string;
  amount: string;
}

export interface ExpenseOut {
  id: string;
  branch_id: string | null;
  branch_code: string;
  expense_number: string;
  vendor_id: string | null;
  payee_name: string;
  expense_date: string;
  payment_account_id: string;
  payment_account_code: string;
  payment_account_name: string;
  payment_method: string;
  reference_number: string | null;
  total_amount: string;
  status: "posted" | "reversed";
  notes: string | null;
  journal_entry_id: string;
  reversal_journal_entry_id: string | null;
  reversed_by: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  replaces_expense_id: string | null;
  replaces_expense_number: string | null;
  replaced_by_expense_id: string | null;
  replaced_by_expense_number: string | null;
  created_by: string;
  created_by_username: string;
  created_at: string;
  lines: ExpenseLineOut[];
}

export interface PurchaseReturnLineOut {
  id: string;
  line_no: number;
  item_id: string;
  item_sku: string;
  item_name: string;
  po_receipt_line_id: string | null;
  stock_movement_id: string;
  quantity: string;
  return_unit_cost: string;
  inventory_unit_cost: string | null;
  line_total: string;
  unit_of_measure: string;
  entry: UnitEntry | null;
  credit_target: string;
  serial_numbers: string[];
  batches: BatchQuantity[];
}

export interface PurchaseReturnOut {
  id: string;
  branch_id: string | null;
  branch_code: string;
  return_number: string;
  vendor_id: string;
  vendor_name: string;
  purchase_order_id: string | null;
  po_number: string | null;
  vendor_bill_id: string | null;
  bill_number: string | null;
  location_id: string;
  location_code: string;
  return_date: string;
  reason: string;
  total_amount: string;
  status: "posted" | "reversed";
  journal_entry_id: string | null;
  reversal_journal_entry_id: string | null;
  reversed_by: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  created_by: string;
  created_by_username: string;
  created_at: string;
  lines: PurchaseReturnLineOut[];
}

export interface PayablesReconciliationOut {
  ap_gl_balance: string;
  open_bills_balance: string;
  unlinked_vendor_ap_credits: string;
  subledger_ap_balance: string;
  ap_variance: string;
  is_ap_reconciled: boolean;
  grni_gl_balance: string;
  unbilled_receipts_value: string;
  grni_variance: string;
  is_grni_reconciled: boolean;
  clearing_gl_balance: string;
  billed_not_received_value: string;
  clearing_variance: string;
  is_clearing_reconciled: boolean;
  advances_gl_balance: string;
  open_advances_balance: string;
  advances_variance: string;
  is_advances_reconciled: boolean;
}

export interface CustomerSummary {
  recipient: Recipient;
  open_invoice_count: number;
  total_invoiced: string;
  total_collected: string;
  total_credited: string;
  open_ar_balance: string;
}

export type QuotationStatus =
  | "draft"
  | "sent"
  | "accepted"
  | "converted"
  | "cancelled"
  | "expired";

export type SalesInvoiceStatus =
  | "draft"
  | "posted"
  | "partially_paid"
  | "paid"
  | "reversed";

export interface QuotationLineOut {
  id: string;
  line_no: number;
  item_id: string;
  item_sku: string;
  item_name: string;
  item_type: ItemType;
  unit_of_measure: string;
  is_serialized: boolean;
  description: string;
  quantity: string;
  unit_price: string;
  discount_percent: string;
  discount_amount: string;
  line_subtotal: string;
  line_total: string;
  entry: UnitEntry | null;
  /** Lowest allowed price per typed unit; null without `costs:read`. */
  min_price_snapshot: string | null;
  min_price_overridden: boolean;
  min_price_override_reason: string | null;
  below_min_price: boolean;
}

export interface QuotationOut {
  id: string;
  branch_id: string | null;
  branch_code: string;
  quotation_number: string;
  customer_id: string;
  customer_name: string;
  location_id: string | null;
  location_code: string | null;
  price_tier_id: string | null;
  quote_date: string;
  valid_until: string | null;
  status: QuotationStatus;
  subtotal: string;
  discount_total: string;
  total: string;
  converted_invoice_id: string | null;
  terms: string | null;
  notes: string | null;
  created_by: string;
  created_by_username: string;
  created_at: string;
  lines: QuotationLineOut[];
}

export interface SalesInvoiceLineOut {
  id: string;
  line_no: number;
  item_id: string;
  item_sku: string;
  item_name: string;
  item_type: ItemType;
  unit_of_measure: string;
  is_serialized: boolean;
  shipment_item_id: string | null;
  stock_movement_id: string | null;
  description: string;
  quantity: string;
  quantity_returned: string;
  quantity_returnable: string;
  unit_price: string;
  discount_percent: string;
  /** All discounts of the line, with its part of the discount on the bill. */
  discount_amount: string;
  bill_discount_amount: string;
  /** Saving of the offer, also included. */
  offer_discount_amount: string;
  offer_name: string | null;
  line_subtotal: string;
  line_total: string;
  entry: UnitEntry | null;
  /** Lowest allowed price per typed unit; null without `costs:read`. */
  min_price_snapshot: string | null;
  min_price_overridden: boolean;
  min_price_override_reason: string | null;
  below_min_price: boolean;
  cogs_unit_cost: string | null;
  cogs_total: string | null;
  serial_numbers: string[];
  tracks_batches: boolean;
  /** Sold; on a draft the chosen ones (none = the system chooses). */
  batches: BatchQuantity[];
  /** Can still come back. */
  batches_returnable: BatchQuantity[];
}

export interface SalesInvoiceSummary {
  id: string;
  branch_id: string | null;
  branch_code: string;
  invoice_number: string;
  customer_id: string;
  customer_name: string;
  quotation_id: string | null;
  quotation_number: string | null;
  shipment_id: string | null;
  shipment_code: string | null;
  location_id: string;
  location_code: string;
  invoice_date: string;
  due_date: string;
  status: SalesInvoiceStatus;
  subtotal: string;
  discount_total: string;
  /** Part of `discount_total` that was given on the whole bill. */
  bill_discount_total: string;
  /** Part of `discount_total` from offers. */
  offer_discount_total: string;
  total: string;
  amount_paid: string;
  amount_credited: string;
  balance_due: string;
  total_cogs: string | null;
  credit_limit_overridden: boolean;
  price_tier_id: string | null;
  /** A draft that cannot be posted: a line is below its minimum price. */
  below_min_price: boolean;
  journal_entry_id: string | null;
  created_at: string;
}

export interface SalesInvoiceDetail extends SalesInvoiceSummary {
  credit_limit_approved_by: string | null;
  credit_limit_override_reason: string | null;
  reversal_journal_entry_id: string | null;
  reversed_by: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  notes: string | null;
  created_by: string;
  created_by_username: string;
  posted_by: string | null;
  posted_by_username: string | null;
  posted_at: string | null;
  lines: SalesInvoiceLineOut[];
}

export interface CustomerPaymentAllocationOut {
  id: string;
  invoice_id: string;
  invoice_number: string;
  amount_applied: string;
}

export interface CustomerPaymentOut {
  id: string;
  branch_id: string | null;
  branch_code: string;
  payment_number: string;
  customer_id: string;
  customer_name: string;
  payment_date: string;
  deposit_account_id: string;
  deposit_account_code: string;
  deposit_account_name: string;
  payment_method: string;
  payment_mode_name?: string | null;
  reference_number: string | null;
  total_amount: string;
  status: string;
  notes: string | null;
  journal_entry_id: string;
  reversal_journal_entry_id: string | null;
  reversed_by: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  created_by: string;
  created_by_username: string;
  created_at: string;
  allocations: CustomerPaymentAllocationOut[];
}

export interface SalesReturnLineOut {
  id: string;
  line_no: number;
  item_id: string;
  item_sku: string;
  item_name: string;
  sales_invoice_line_id: string;
  stock_movement_id: string | null;
  condition: "good_condition" | "needs_inspection" | "damaged" | "defective";
  quantity: string;
  return_unit_price: string;
  line_total: string;
  unit_of_measure: string;
  entry: UnitEntry | null;
  cogs_unit_cost: string | null;
  cogs_total: string | null;
  serial_numbers: string[];
  batches: BatchQuantity[];
}

export interface CustomerRefund {
  id: string;
  refund_number: string;
  refund_date: string;
  payment_mode_id: string;
  payment_mode_name: string;
  amount: string;
  reference_number: string | null;
  status: "posted" | "reversed";
  reversal_reason: string | null;
}

export interface SalesReturnOut {
  id: string;
  branch_id: string | null;
  branch_code: string;
  return_number: string;
  customer_id: string;
  customer_name: string;
  sales_invoice_id: string;
  invoice_number: string;
  location_id: string;
  location_code: string;
  return_date: string;
  reason: string;
  total_amount: string;
  total_cogs_restored: string | null;
  total_shrinkage_loss: string | null;
  credit_applied_to_invoice: string;
  /** Credit paid back or used for other bills. */
  credit_used: string;
  credit_left: string;
  exchange_invoice_number: string | null;
  refunds: CustomerRefund[];
  status: "posted" | "reversed";
  journal_entry_id: string | null;
  reversal_journal_entry_id: string | null;
  reversed_by: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  created_by: string;
  created_by_username: string;
  created_at: string;
  lines: SalesReturnLineOut[];
}

export interface ReceivablesReconciliationOut {
  ar_gl_balance: string;
  open_invoices_balance: string;
  unapplied_sales_credits: string;
  subledger_ar_balance: string;
  ar_variance: string;
  is_ar_reconciled: boolean;
  sni_gl_balance: string | null;
  uninvoiced_shipments_cogs: string | null;
  sni_variance: string | null;
  is_sni_reconciled: boolean;
}

// ---------------------------------------------------------------------------
// ERP Phase 5a — Banking (register, bank transactions, reconciliation)
// ---------------------------------------------------------------------------

export type BankTransactionType = "deposit" | "withdrawal" | "transfer";
export type BankReconciliationStatus = "in_progress" | "completed" | "voided";

export interface BankAccountSummary {
  id: string;
  code: string;
  name: string;
  is_active: boolean;
  /** Set for the cash drawer of a counter: counted when it closes, never reconciled. */
  counter_id: string | null;
  gl_balance: string;
  /** "company": company balance (All branches); "branch_activity": the scope's net
   * activity on the shared account (not a bank balance, may be negative). */
  balance_scope?: "company" | "branch_activity";
  last_reconciled_date: string | null;
  last_reconciled_balance: string | null;
  uncleared_count: number;
  in_progress_reconciliation_id: string | null;
}

export interface BankRegisterLine {
  journal_line_id: string;
  journal_entry_id: string;
  entry_number: string;
  entry_date: string;
  source_type: string;
  source_reference: string | null;
  memo: string | null;
  description: string | null;
  payee: string | null;
  deposit: string;
  payment: string;
  running_balance: string;
  cleared_status: "uncleared" | "cleared" | "reconciled";
}

export interface BankRegister {
  account_id: string;
  account_code: string;
  account_name: string;
  date_from: string | null;
  date_to: string | null;
  opening_balance: string;
  closing_balance: string;
  lines: BankRegisterLine[];
}

export interface BankTransactionOut {
  /** Branch of the document (Phase 1). */
  branch_id?: string | null;
  branch_code?: string;
  id: string;
  transaction_number: string;
  transaction_type: BankTransactionType;
  bank_account_id: string;
  bank_account_name: string;
  offset_account_id: string | null;
  offset_account_name: string | null;
  to_bank_account_id: string | null;
  to_bank_account_name: string | null;
  recipient_id: string | null;
  payee_name: string | null;
  transaction_date: string;
  amount: string;
  reference_number: string | null;
  memo: string | null;
  status: "posted" | "reversed";
  journal_entry_id: string;
  reversal_journal_entry_id: string | null;
  reversal_reason: string | null;
  created_by_username: string | null;
  created_at: string;
}

export interface ReconciliationLine {
  journal_line_id: string;
  entry_number: string;
  entry_date: string;
  source_type: string;
  source_reference: string | null;
  description: string | null;
  payee: string | null;
  deposit: string;
  payment: string;
  cleared: boolean;
  branch_id?: string | null;
  branch_code?: string;
}

export interface ReconciliationOut {
  /** Metadata only (head office): bank reconciliation is company-wide in v1. */
  branch_id?: string | null;
  branch_code?: string;
  id: string;
  bank_account_id: string;
  bank_account_code: string;
  bank_account_name: string;
  statement_date: string;
  beginning_balance: string;
  statement_ending_balance: string;
  cleared_deposits: string;
  cleared_payments: string;
  cleared_balance: string;
  difference: string;
  status: BankReconciliationStatus;
  notes: string | null;
  started_by_username: string | null;
  started_at: string;
  completed_by_username: string | null;
  completed_at: string | null;
  void_reason: string | null;
  lines: ReconciliationLine[];
}

// ---------------------------------------------------------------------------
// ERP Phase 5b — Recurring transactions (templates generate DRAFTS for approval)
// ---------------------------------------------------------------------------

export type RecurringTemplateType = "journal_entry" | "vendor_bill" | "sales_invoice";
export type RecurringFrequency = "daily" | "weekly" | "monthly" | "quarterly" | "yearly";
export type RecurringTemplateStatus = "active" | "paused" | "ended";

export interface RecurringRunOut {
  /** Branch of the document (Phase 1). */
  branch_id?: string | null;
  branch_code?: string;
  id: string;
  template_id: string;
  template_name: string;
  scheduled_date: string;
  document_type: RecurringTemplateType;
  document_id: string;
  document_number: string;
  document_status: string | null;
  created_by_username: string | null;
  created_at: string;
}

export interface RecurringTemplateOut {
  /** Branch of the document (Phase 1). */
  branch_id?: string | null;
  branch_code?: string;
  id: string;
  name: string;
  template_type: RecurringTemplateType;
  frequency: RecurringFrequency;
  interval_count: number;
  start_date: string;
  end_date: string | null;
  max_occurrences: number | null;
  due_in_days: number | null;
  next_run_date: string | null;
  occurrences_generated: number;
  status: RecurringTemplateStatus;
  payload: Record<string, unknown>;
  notes: string | null;
  last_run_at: string | null;
  last_error: string | null;
  created_by_username: string | null;
  created_at: string;
  runs: RecurringRunOut[];
}

export interface RecurringRunDueResult {
  as_of: string;
  generated: RecurringRunOut[];
  errors: {
    template_id: string;
    template_name: string;
    scheduled_date: string;
    error: string;
  }[];
}

// ---- ERP Phase 5c: fixed assets
export type FixedAssetStatus = "active" | "fully_depreciated" | "disposed" | "voided";
export type FixedAssetAcquisitionMode = "post_journal" | "already_recorded";

export interface DepreciationEntryOut {
  id: string;
  run_id: string;
  run_number: string;
  asset_id: string;
  asset_number: string;
  asset_name: string;
  period_end: string;
  amount: string;
  is_reversed: boolean;
}

export interface FixedAssetOut {
  /** Branch of the document (Phase 1). */
  branch_id?: string | null;
  branch_code?: string;
  id: string;
  asset_number: string;
  name: string;
  description: string | null;
  category: string | null;
  tag_number: string | null;
  location_id: string | null;
  location_name: string | null;
  vendor_id: string | null;
  vendor_name: string | null;
  asset_account_id: string;
  asset_account_name: string;
  accumulated_depreciation_account_id: string;
  accumulated_depreciation_account_name: string;
  depreciation_expense_account_id: string;
  depreciation_expense_account_name: string;
  acquisition_date: string;
  in_service_date: string;
  cost: string;
  salvage_value: string;
  useful_life_months: number;
  method: string;
  monthly_depreciation: string;
  opening_accumulated_depreciation: string;
  opening_depreciated_through: string | null;
  accumulated_depreciation: string;
  book_value: string;
  depreciated_through: string | null;
  status: FixedAssetStatus;
  acquisition_mode: FixedAssetAcquisitionMode;
  acquisition_journal_entry_id: string | null;
  disposal_date: string | null;
  disposal_proceeds: string | null;
  disposal_gain_loss: string | null;
  disposal_journal_entry_id: string | null;
  disposal_notes: string | null;
  void_reason: string | null;
  created_at: string;
  entries: DepreciationEntryOut[];
}

export interface FixedAssetScheduleLine {
  period_end: string;
  amount: string;
  accumulated: string;
  book_value: string;
  status: "opening" | "posted" | "projected";
}

export interface DepreciationRunOut {
  id: string;
  run_number: string;
  period_end: string;
  total_amount: string;
  asset_count: number;
  status: "posted" | "reversed";
  journal_entry_id: string;
  reversal_journal_entry_id: string | null;
  reversal_reason: string | null;
  created_by_username: string | null;
  created_at: string;
  entries: DepreciationEntryOut[];
}

export interface DepreciationPreviewOut {
  period_end: string;
  total_amount: string;
  lines: {
    asset_id: string;
    asset_number: string;
    asset_name: string;
    period_end: string;
    amount: string;
  }[];
}

// ---- ERP Phase 6: financial reports & quick sale
export interface StatementLine {
  account_id: string | null;
  code: string | null;
  name: string;
  account_subtype: string | null;
  amount: string;
}

export interface StatementSection {
  key: string;
  title: string;
  lines: StatementLine[];
  total: string;
}

/** Branches a report covers (Phase 1 part 2d). */
export interface ReportBranchScope {
  mode: "branch" | "branches" | "all";
  branch_ids: string[];
  branch_codes: string[];
  label: string;
}

export interface ProfitAndLossOut {
  branch_scope?: ReportBranchScope | null;
  start_date: string;
  end_date: string;
  sections: StatementSection[];
  total_income: string;
  total_cogs: string;
  gross_profit: string;
  total_expenses: string;
  operating_profit: string;
  total_other_income: string;
  net_income: string;
}

export interface BalanceSheetOut {
  branch_scope?: ReportBranchScope | null;
  as_of: string;
  fiscal_year_start: string;
  sections: StatementSection[];
  total_assets: string;
  total_liabilities: string;
  total_equity: string;
  total_liabilities_and_equity: string;
  is_balanced: boolean;
}

export interface TrialBalanceOut {
  branch_scope?: ReportBranchScope | null;
  as_of: string;
  lines: {
    account_id: string;
    code: string;
    name: string;
    account_type: string;
    debit: string;
    credit: string;
  }[];
  total_debit: string;
  total_credit: string;
  is_balanced: boolean;
}

export interface AgingDocument {
  document_id: string;
  document_number: string;
  document_type: "invoice" | "bill" | "credit";
  document_date: string;
  due_date: string | null;
  days_past_due: number;
  bucket: string;
  balance: string;
}

export interface AgingRow {
  party_id: string;
  party_name: string;
  current: string;
  days_1_30: string;
  days_31_60: string;
  days_61_90: string;
  days_over_90: string;
  unapplied_credits: string;
  total: string;
  documents: AgingDocument[];
}

export interface AgingReportOut {
  branch_scope?: ReportBranchScope | null;
  kind: "receivables" | "payables";
  as_of: string;
  rows: AgingRow[];
  totals: AgingRow;
  control_account_balance: string;
  ties_to_gl: boolean;
}

export interface SalesByCustomerRow {
  customer_id: string;
  customer_name: string;
  invoice_count: number;
  gross_sales: string;
  returns: string;
  net_sales: string;
  cogs: string | null;
  gross_profit: string | null;
  margin_percent: string | null;
}

export interface SalesByItemRow {
  item_id: string;
  sku: string;
  item_name: string;
  quantity_sold: string;
  quantity_returned: string;
  net_quantity: string;
  gross_sales: string;
  returns: string;
  net_sales: string;
  cogs: string | null;
  gross_profit: string | null;
  margin_percent: string | null;
}

export interface PurchasesByVendorRow {
  vendor_id: string;
  vendor_name: string;
  bill_count: number;
  bills_total: string;
  expense_count: number;
  expenses_total: string;
  returns_total: string;
  net_purchases: string;
  paid_in_period: string;
  open_balance: string;
}

export interface AccountLedgerOut {
  branch_scope?: ReportBranchScope | null;
  account_id: string;
  code: string;
  name: string;
  normal_balance: string;
  start_date: string;
  end_date: string;
  opening_balance: string;
  total_debit: string;
  total_credit: string;
  closing_balance: string;
  lines: {
    journal_entry_id: string;
    entry_number: string;
    entry_date: string;
    source_type: string;
    source_reference: string | null;
    memo: string;
    description: string | null;
    debit: string;
    credit: string;
    balance: string;
  }[];
}

export interface QuickSaleOut {
  invoice: SalesInvoiceDetail;
  payment: CustomerPaymentOut;
  amount_tendered: string | null;
  change_due: string;
}

// ── Offers ───────────────────────────────────────────────────────────────────
export type OfferRule =
  | { kind: "percent"; percent: string }
  | { kind: "fixed_price"; price: string }
  | { kind: "buy_get"; buy: number; free: number }
  | { kind: "slab"; steps: { from_quantity: string; percent: string }[] };

export interface Named {
  id: string;
  name: string;
}

export interface Offer {
  id: string;
  name: string;
  name_bn: string | null;
  rule: OfferRule;
  applies_to: "all" | "products" | "categories";
  items: Named[];
  categories: Named[];
  /** Null = every branch. */
  branches: Named[] | null;
  starts_on: string;
  ends_on: string | null;
  allow_extra_discount: boolean;
  for_price_groups: boolean;
  status: "running" | "planned" | "ended" | "stopped";
  below_minimum_confirmed: boolean;
  created_by_name: string;
  bill_count: number;
  saved_total: string;
}

export interface OfferCheck {
  product_count: number;
  below_minimum_count: number;
  below_minimum: {
    item_id: string;
    sku: string;
    name: string;
    unit: string;
    branch_name: string | null;
    price: string;
    offer_price: string;
    min_price: string | null;
  }[];
}

// ── Checkout at a counter ────────────────────────────────────────────────────
export interface PricedLine {
  item_id: string;
  sku: string;
  subtotal: string;
  offer_discount: string;
  offer_name: string | null;
  /** False: the offer allows no other discount. */
  extra_discount_allowed: boolean;
  /** "1 more free: ...". */
  offer_hint: string | null;
  line_discount: string;
  bill_discount: string;
  total: string;
}

export interface PricedCart {
  /** In the order of the cart. */
  lines: PricedLine[];
  subtotal: string;
  offer_discount: string;
  line_discount: string;
  bill_discount: string;
  to_pay: string;
  needs_approval: ApprovalNeed[];
}

export interface ApprovalNeed {
  kind: "discount" | "due" | "return" | "late" | "cancel";
  message: string;
}

export interface PosApproval {
  id: string;
  approved_by_name: string;
  expires_at: string;
}

export interface CheckoutOut {
  invoice: SalesInvoiceDetail;
  payments: CustomerPaymentOut[];
  to_pay: string;
  due_amount: string;
  /** Paid with credit of the customer, or with the goods of an exchange. */
  credit_used: string;
  cash_tendered: string | null;
  change_due: string;
  approved_by_name: string | null;
}

// ── Papers and prints ───────────────────────────────────────────────────────
export type PrintLanguage = "en" | "bn" | "both";
export type PaperSize = "receipt" | "a4";
export type PrintKind = "bill" | "return";

export interface PaperLine {
  name: string;
  name_bn: string | null;
  quantity: string;
  unit_of_measure: string;
  entry: UnitEntry | null;
  /** Per typed unit. */
  unit_price: string;
  /** On this line, without the offer and the discount on the whole bill. */
  discount: string;
  offer_name: string | null;
  offer_name_bn: string | null;
  offer_discount: string;
  amount: string;
  serial_numbers: string[];
}

export interface PaperMoney {
  name: string;
  name_bn: string | null;
  amount: string;
  reference: string | null;
  day: string;
}

export interface PaperBill {
  number: string;
  due_date: string;
  lines: PaperLine[];
  bill_discount: string;
  offer_discount: string;
  total: string;
  credit_used: string;
  payments: PaperMoney[];
  cash_tendered: string | null;
  change: string | null;
  goods_back: { return_number: string; day: string; amount: string }[];
  taken_off: string;
  due: string;
}

export interface PaperReturn {
  number: string;
  of_bill: string;
  lines: Pick<
    PaperLine,
    "name" | "name_bn" | "quantity" | "unit_of_measure" | "entry" | "amount"
  >[];
  total: string;
  taken_off: string;
  refunds: PaperMoney[];
  kept_credit: string;
}

/** Only `bill`: a bill. Only `goods_back`: a return. Both: an exchange. */
export interface Paper {
  kind: PrintKind;
  id: string;
  number: string;
  language: PrintLanguage;
  company_name: string;
  company_name_bn: string | null;
  logo_id: string | null;
  branch_name: string;
  branch_name_bn: string | null;
  address: string | null;
  phone: string | null;
  vat_bin: string | null;
  /** null: made in the office. */
  counter_code: string | null;
  served_by: string;
  made_at: string;
  day: string;
  customer_name: string | null;
  customer_phone: string | null;
  customer_address: string | null;
  is_cancelled: boolean;
  bill: PaperBill | null;
  goods_back: PaperReturn | null;
  print_count: number;
  is_copy: boolean;
  printed_at: string | null;
  prints: {
    number: number;
    paper: PaperSize | "unknown";
    printed_by: string | null;
    printed_at: string;
  }[];
}

export interface Printable {
  kind: PrintKind;
  id: string;
  number: string;
  day: string;
  made_at: string;
  customer_name: string;
  total: string;
  is_cancelled: boolean;
  print_count: number;
}

// ── Returns, exchange and cancelling at a counter ────────────────────────────
export interface CustomerCredit {
  available: string;
}

export interface CounterBill {
  id: string;
  invoice_number: string;
  invoice_date: string;
  customer_name: string;
  total: string;
  balance_due: string;
  line_count: number;
}

export interface BillPayment {
  name: string;
  amount: string;
  reference: string | null;
}

export interface CounterBillDetail {
  invoice: SalesInvoiceDetail;
  payments: BillPayment[];
  days_since: number;
  /** The last day for returns is over. */
  is_late: boolean;
  return_days: number | null;
  /** Why the whole bill cannot be cancelled; null = it can. */
  cancel_problem: string | null;
}

export interface PricedReturn {
  /** `lost_offer`: the goods that are kept no longer earn this offer in full. */
  lines: { sales_invoice_line_id: string; amount: string; lost_offer: string | null }[];
  goods: string;
  /** Part of `goods` that only lowers what is still owed for the old bill. */
  settles_due: string;
  new_bill: PricedCart | null;
  to_pay: string;
  to_give_back: string;
  may_keep_credit: boolean;
  needs_approval: ApprovalNeed[];
}

export interface CounterReturnOut {
  sales_return: SalesReturnOut;
  refunds: CustomerRefund[];
  given_back: string;
  kept_credit: string;
  /** The new bill of an exchange. */
  sale: CheckoutOut | null;
  approved_by_name: string | null;
}

export interface CancelledBill {
  invoice_number: string;
  total: string;
  given_back: BillPayment[];
  credit_back: string;
  approved_by_name: string | null;
}

export interface CounterCustomer {
  id: string;
  name: string;
  phone: string | null;
}

/** A bill that waits at the counter. */
export interface HeldBill {
  id: string;
  number: number;
  business_date: string;
  label: string | null;
  customer_name: string | null;
  held_by_name: string;
  held_at: string;
  line_count: number;
  goods: string[];
}

export interface HeldLine {
  item_id: string;
  quantity: string | null;
  unit_price: string | null;
  entry: UnitEntry | null;
  discount_percent: string;
  discount_amount: string | null;
  serial_numbers: string[];
  batches: { batch_id: string; quantity: string }[] | null;
  is_label: boolean;
}

export interface RecalledBill {
  id: string;
  number: number;
  customer: CounterCustomer | null;
  cart: {
    location_id: string | null;
    lines: HeldLine[];
    bill_discount_percent: string | null;
    bill_discount_amount: string | null;
  };
  items: ItemWithStock[];
}

// ── Document attachments (invoice images / PDFs) ─────────────────────────────
export type AttachmentEntityType = "vendor_bill" | "expense" | "sales_invoice";
export type AttachmentPartyType = "vendor" | "client";

export interface Attachment {
  id: string;
  entity_type: AttachmentEntityType;
  entity_id: string;
  document_number: string;
  party_type: AttachmentPartyType;
  party_id: string | null;
  party_name: string;
  /** Month folder, YYYY-MM (document date). */
  period: string;
  original_filename: string;
  content_type: string;
  size_bytes: number;
  original_size_bytes: number;
  width: number | null;
  height: number | null;
  /** Same-origin URL (session cookie) — usable directly in <img src> and links. */
  file_url: string;
  uploaded_by_username: string;
  uploaded_at: string;
}

export interface FolderParty {
  party_name: string;
  file_count: number;
}

export interface FolderMonth {
  period: string;
  vendors: FolderParty[];
  clients: FolderParty[];
}

export interface PriceTier {
  id: string;
  code: string;
  name: string;
  name_bn: string | null;
  is_system: boolean;
  is_active: boolean;
  sort_order: number;
}

export type PriceSource = "branch" | "head_office";

/** One unit of an item for the chosen price group, branch and day. */
export interface PriceCell {
  unit_code: string;
  is_base_unit: boolean;
  unit_factor: string;
  is_active: boolean;
  own_price: string | null;
  min_price: string | null;
  effective_from: string | null;
  next_price: string | null;
  next_from: string | null;
  /** What a sale would use. */
  price: string | null;
  calculated: boolean;
  source: PriceSource | null;
  source_tier_id: string | null;
  central_price: string | null;
  /** The minimum a sale must reach, also when the field is blank. */
  effective_min_price: string | null;
}

export interface PriceItem {
  item_id: string;
  sku: string;
  name: string;
  name_bn: string | null;
  unit_of_measure: string;
  price_locked: boolean;
  branch_prices_locked: boolean;
  units: PriceCell[];
}

/** A branch price below the head-office minimum. */
export interface PriceConflict {
  branch_code: string;
  sku: string;
  unit_code: string;
  tier_code: string;
  price: string;
  central_min_price: string | null;
}

export interface PriceConflictList {
  conflicts: PriceConflict[];
  /** In branches the user cannot open. */
  other_conflicts: number;
}

export interface PriceSaveResult extends PriceConflictList {
  changed: number;
  unchanged: number;
}

export interface PriceImportResult extends PriceSaveResult {
  rows: number;
  errors: { row: number; sku: string; message: string }[];
  changes: {
    row: number;
    sku: string;
    unit_code: string;
    /** Pack size; null for the base unit. */
    unit_factor: string | null;
    base_unit: string;
    tier_code: string;
    branch_code: string | null;
    effective_from: string;
    old_price: string | null;
    price: string | null;
    old_min_price: string | null;
    min_price: string | null;
  }[];
}

export interface PriceHistoryRow {
  id: string;
  unit_code: string;
  /** Pack size the price was made for; null for the base unit. */
  unit_factor: string | null;
  tier_id: string;
  tier_name: string;
  branch_id: string | null;
  branch_code: string | null;
  price: string | null;
  min_price: string | null;
  effective_from: string;
  created_by_username: string | null;
  updated_at: string;
}

export interface ResolvedPrice {
  item_id: string;
  unit_code: string;
  is_base_unit: boolean;
  unit_factor: string;
  /** Null: no selling price, the user types one. */
  price: string | null;
  calculated: boolean;
  source: PriceSource | null;
  /** For whole packs. */
  min_price: string | null;
  /** Packs only: rate for the part of a pack in a quantity like 1.5. */
  min_price_part: string | null;
}

// ------------------------------------------- counters, cash drawers, payment methods, day close

export interface Counter {
  id: string;
  branch_id: string;
  branch_code: string;
  code: string;
  name: string;
  cash_account_id: string;
  cash_account_code: string;
  default_float: string;
  is_active: boolean;
  open_session_id: string | null;
  opened_by_name: string | null;
  opened_at: string | null;
  business_date: string | null;
}

export interface SafeAccount {
  account_id: string;
  code: string;
  name: string;
}

export interface CounterList {
  counters: Counter[];
  safe: SafeAccount | null;
  suggested_safe: SafeAccount | null;
}

export interface PaymentMode {
  id: string;
  code: string;
  name: string;
  name_bn: string | null;
  kind: "cash" | "card" | "bank" | "mfs";
  settlement_account_id: string | null;
  settlement_account_name: string | null;
  charge_pct: string;
  requires_reference: boolean;
  is_active: boolean;
  sort_order: number;
}

export interface MethodTotal {
  payment_mode_id: string | null;
  name: string;
  count: number;
  amount: string;
  charge: string;
  /** Given back to customers; not taken off `amount`. */
  refunded: string;
}

export interface DrawerSession {
  id: string;
  number: string;
  counter_id: string;
  counter_code: string;
  counter_name: string;
  cash_account_id: string;
  branch_id: string;
  branch_code: string;
  business_date: string;
  status: "open" | "closed";
  opened_by: string;
  opened_by_name: string;
  opened_at: string;
  opening_float: string;
  /** Null while the drawer is open, except for people who may close the day. */
  expected_cash: string | null;
  counted_cash: string | null;
  /** Below 0: short, above 0: over. */
  difference: string | null;
  denominations: Record<string, string> | null;
  note: string | null;
  closed_by_name: string | null;
  closed_at: string | null;
  is_day_over: boolean;
  flows: { kind: string; amount: string }[] | null;
  methods: MethodTotal[] | null;
}

export interface CurrentDrawer {
  session: DrawerSession | null;
  branch_uses_drawers: boolean;
  shop_day: string;
  shop_day_ends_at: string;
}

export interface DayClosing {
  id: string;
  branch_id: string;
  branch_code: string;
  business_date: string;
  status: "closed" | "reopened";
  safe_expected: string;
  safe_counted: string;
  difference: string;
  note: string | null;
  closed_by_name: string;
  closed_at: string;
  reopened_by_name: string | null;
  reopened_at: string | null;
  reopen_reason: string | null;
  is_latest: boolean;
}

export interface DayPreview {
  branch_id: string;
  branch_code: string;
  business_date: string;
  closing: DayClosing | null;
  sessions: DrawerSession[];
  methods: MethodTotal[];
  safe: SafeAccount | null;
  safe_expected: string | null;
  blockers: string[];
}

// --- Cash book and bank book (read only)

export type BookGroup = "cash" | "wallet" | "bank";

export interface BookFigures {
  opening: string;
  money_in: string;
  money_out: string;
  closing: string;
}

export interface BookAccount extends BookFigures {
  account_id: string;
  code: string;
  name: string;
  group: BookGroup;
  drawer_branch: string | null;
  is_active: boolean;
}

export interface CashBookOverview {
  today: string;
  date_from: string;
  date_to: string;
  accounts: BookAccount[];
  groups: (BookFigures & { group: BookGroup })[];
  /** False: entries of other branches are missing. */
  whole_company: boolean;
  branch_scope: ReportBranchScope;
}

export interface BookEntry {
  journal_entry_id: string;
  entry_number: string;
  entry_date: string;
  made_at: string;
  made_by: string;
  branch_code: string;
  source_type: string;
  /** For a reversal: what it takes back. */
  undoes: string | null;
  document: string | null;
  bills: string[];
  party: string | null;
  reference: string | null;
  note: string | null;
  money_in: string;
  money_out: string;
  balance: string;
}

export interface CashBook extends BookFigures {
  account_id: string | null;
  group: BookGroup;
  code: string | null;
  name: string | null;
  today: string;
  date_from: string;
  date_to: string;
  /** Moves between the accounts of a group. */
  left_out: number;
  kinds: { source_type: string; money_in: string; money_out: string }[];
  days: { day: string; money_in: string; money_out: string; balance: string }[];
  entries: BookEntry[];
  total: number;
  page: number;
  page_size: number;
  whole_company: boolean;
  branch_scope: ReportBranchScope;
}
