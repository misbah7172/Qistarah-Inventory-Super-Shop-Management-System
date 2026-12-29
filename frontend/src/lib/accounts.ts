import type { Account, AccountSubtype, AccountType } from "@/types/api";

export const ACCOUNT_TYPES: Array<{ value: AccountType; label: string }> = [
  { value: "asset", label: "Asset" },
  { value: "liability", label: "Liability" },
  { value: "equity", label: "Equity" },
  { value: "income", label: "Income" },
  { value: "cogs", label: "Cost of Goods Sold" },
  { value: "expense", label: "Expense" },
];

export const SUBTYPES_BY_TYPE: Record<
  AccountType,
  Array<{ value: AccountSubtype; label: string }>
> = {
  asset: [
    { value: "cash_bank", label: "Cash / Bank" },
    { value: "accounts_receivable", label: "Accounts Receivable" },
    { value: "inventory", label: "Inventory Asset" },
    { value: "other_current_asset", label: "Other Current Asset" },
    { value: "fixed_asset", label: "Fixed Asset" },
    { value: "accumulated_depreciation", label: "Accumulated Depreciation" },
    { value: "vendor_advance", label: "Advances to Vendors" },
  ],
  liability: [
    { value: "accounts_payable", label: "Accounts Payable" },
    { value: "grni", label: "Goods Received Not Invoiced (GRNI)" },
    { value: "other_current_liability", label: "Other Current Liability" },
  ],
  equity: [
    { value: "opening_balance_equity", label: "Opening Balance Equity" },
    { value: "retained_earnings", label: "Retained Earnings" },
    { value: "owner_equity", label: "Owner's Equity / Capital" },
  ],
  income: [
    { value: "sales_revenue", label: "Sales Revenue" },
    { value: "other_income", label: "Other Income" },
  ],
  cogs: [{ value: "cogs", label: "Cost of Goods Sold" }],
  expense: [
    { value: "operating_expense", label: "Operating Expense" },
    { value: "inventory_adjustment", label: "Inventory Adjustment & Shrinkage" },
    { value: "bank_charges", label: "Bank Service Charges" },
    { value: "depreciation_expense", label: "Depreciation Expense" },
  ],
};

/** Accounts a payment can use: every active cash or bank account, but of the cash drawers only the
 * own open one (`ownDrawer` = its account). The server refuses the others. */
export function moneyAccounts<
  A extends Pick<Account, "id" | "is_active" | "account_subtype" | "counter_id">,
>(accounts: A[] | undefined, ownDrawer: string | null): A[] {
  return (accounts ?? []).filter(
    (a) =>
      a.is_active &&
      a.account_subtype === "cash_bank" &&
      (!a.counter_id || a.id === ownDrawer)
  );
}

/** Subledger-controlled accounts: only posted by their own documents, never picked freely. */
export const CONTROL_SUBTYPES = new Set<string>([
  "inventory",
  "inventory_in_transit",
  "shipped_not_invoiced",
  "accounts_receivable",
  "accounts_payable",
  "grni",
  "prepaid_unreceived",
  "vendor_advance",
  "opening_balance_equity",
]);

export function typeOfSubtype(subtype: AccountSubtype): AccountType {
  for (const t of ACCOUNT_TYPES) {
    if (SUBTYPES_BY_TYPE[t.value].some((s) => s.value === subtype)) return t.value;
  }
  return "asset";
}

export function subtypeLabel(subtype: AccountSubtype): string {
  for (const t of ACCOUNT_TYPES) {
    const hit = SUBTYPES_BY_TYPE[t.value].find((s) => s.value === subtype);
    if (hit) return hit.label;
  }
  return subtype.replace(/_/g, " ");
}

const ALL_SUBTYPES = ACCOUNT_TYPES.flatMap((t) => SUBTYPES_BY_TYPE[t.value].map((s) => s.value));

/**
 * Account kinds a dropdown may quick-create. Control accounts are never offered here —
 * they are created deliberately from Chart of Accounts.
 */
export const QUICK_ADD_SUBTYPES = {
  bank: ["cash_bank"] as AccountSubtype[],
  postable: ALL_SUBTYPES.filter((s) => !CONTROL_SUBTYPES.has(s)),
  /** Category side of a bank deposit/withdrawal: any non-control account except banks. */
  bankOffset: ALL_SUBTYPES.filter((s) => !CONTROL_SUBTYPES.has(s) && s !== "cash_bank"),
  expense: SUBTYPES_BY_TYPE.expense.map((s) => s.value),
  adjustmentOffset: [...SUBTYPES_BY_TYPE.expense, ...SUBTYPES_BY_TYPE.cogs].map((s) => s.value),
  fixedAsset: ["fixed_asset"] as AccountSubtype[],
  accumulatedDepreciation: ["accumulated_depreciation"] as AccountSubtype[],
  assetOffset: ALL_SUBTYPES.filter(
    (s) => !CONTROL_SUBTYPES.has(s) && s !== "fixed_asset" && s !== "accumulated_depreciation"
  ),
};

/** Accounts a stock adjustment may post to: expense or cost of goods sold, and other income when
 * every line adds stock. The server checks the same. */
export function isAdjustmentOffset(
  account: { account_type: AccountType; account_subtype: AccountSubtype },
  onlyIncreases: boolean
): boolean {
  return (
    account.account_type === "expense" ||
    account.account_type === "cogs" ||
    (onlyIncreases && account.account_subtype === "other_income")
  );
}

/** First free code in the conventional range for the account type (1xxx assets, ...). */
export function suggestAccountCode(type: AccountType, existingCodes: string[]): string {
  const base: Record<AccountType, number> = {
    asset: 1000,
    liability: 2000,
    equity: 3000,
    income: 4000,
    cogs: 5000,
    expense: 6000,
  };
  const used = new Set(existingCodes);
  const start = base[type];
  for (let code = start + 10; code < start + 1000; code += 10) {
    if (!used.has(String(code))) return String(code);
  }
  return "";
}
