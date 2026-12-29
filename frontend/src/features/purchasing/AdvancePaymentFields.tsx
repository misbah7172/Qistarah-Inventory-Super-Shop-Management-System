import { useQuery } from "@tanstack/react-query";

import { AccountQuickAddSelect } from "@/components/common/QuickAddEntity";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { apiRequest } from "@/lib/api";
import { useOwnDrawerAccount } from "@/features/pos/cashApi";
import { QUICK_ADD_SUBTYPES, moneyAccounts } from "@/lib/accounts";
import type { Account, PaymentMethod, VendorAdvanceInput } from "@/types/api";

export interface AdvanceDraft {
  amount: string;
  date: string;
  accountId: string;
  method: PaymentMethod;
  reference: string;
}

export function emptyAdvanceDraft(): AdvanceDraft {
  return {
    amount: "",
    date: new Date().toISOString().slice(0, 10),
    accountId: "",
    method: "bank_transfer",
    reference: "",
  };
}

export function advancePayload(d: AdvanceDraft): VendorAdvanceInput {
  return {
    amount: d.amount,
    advance_date: d.date || null,
    payment_account_id: d.accountId || null,
    payment_method: d.method,
    reference_number: d.reference.trim() || null,
  };
}

/** Error text for the advance amount, or null when valid. `max` = what is left on the PO. */
export function advanceAmountError(amount: string, max: number): string | null {
  const n = Number(amount);
  if (!amount.trim() || !Number.isFinite(n) || n <= 0) return "Enter an advance amount";
  if (n > max + 1e-9) return "Advance cannot exceed the amount still due on the order";
  return null;
}

const METHODS: Array<{ value: PaymentMethod; label: string }> = [
  { value: "bank_transfer", label: "Bank transfer" },
  { value: "cash", label: "Cash" },
  { value: "cheque", label: "Cheque" },
  { value: "card", label: "Card" },
  { value: "other", label: "Other" },
];

export function AdvancePaymentFields({
  value,
  onChange,
  max,
}: {
  value: AdvanceDraft;
  onChange: (next: AdvanceDraft) => void;
  /** Maximum advance allowed (order total minus advances already paid). */
  max: number;
}) {
  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
  });
  const ownDrawer = useOwnDrawerAccount();
  const banks = moneyAccounts(accountsQuery.data, ownDrawer);
  const set = (patch: Partial<AdvanceDraft>) => onChange({ ...value, ...patch });
  const pct = (p: number) => set({ amount: (Math.round(max * p * 100) / 100).toFixed(2) });

  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <div className="space-y-1">
        <Label>Amount *</Label>
        <Input
          type="number"
          min="0"
          step="0.01"
          className="text-right font-mono"
          value={value.amount}
          onChange={(e) => set({ amount: e.target.value })}
        />
        <div className="flex gap-1">
          {[0.25, 0.5, 1].map((p) => (
            <Button
              key={p}
              type="button"
              variant="outline"
              size="sm"
              className="h-6 px-2 text-xs"
              disabled={max <= 0}
              onClick={() => pct(p)}
            >
              {p * 100}%
            </Button>
          ))}
        </div>
      </div>
      <div className="space-y-1">
        <Label>Paid from</Label>
        <AccountQuickAddSelect
          allowedSubtypes={QUICK_ADD_SUBTYPES.bank}
          value={value.accountId}
          onChange={(v) => set({ accountId: v })}
        >
          <option value="">Default bank / cash</option>
          {banks.map((a) => (
            <option key={a.id} value={a.id}>
              {a.code} — {a.name}
            </option>
          ))}
        </AccountQuickAddSelect>
      </div>
      <div className="space-y-1">
        <Label>Date</Label>
        <Input type="date" value={value.date} onChange={(e) => set({ date: e.target.value })} />
      </div>
      <div className="space-y-1">
        <Label>Method</Label>
        <Select
          value={value.method}
          onChange={(e) => set({ method: e.target.value as PaymentMethod })}
        >
          {METHODS.map((m) => (
            <option key={m.value} value={m.value}>
              {m.label}
            </option>
          ))}
        </Select>
      </div>
      <div className="space-y-1 sm:col-span-2 lg:col-span-4">
        <Label>Reference</Label>
        <Input
          placeholder="Transfer / cheque number"
          value={value.reference}
          onChange={(e) => set({ reference: e.target.value })}
        />
      </div>
    </div>
  );
}
