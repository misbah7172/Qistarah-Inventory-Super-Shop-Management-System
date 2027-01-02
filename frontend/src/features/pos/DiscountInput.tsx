import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { badDiscount, type Discount } from "@/features/pos/discount";
import { useCurrency } from "@/lib/currency";

interface DiscountInputProps {
  id?: string;
  label: string;
  value: Discount;
  onChange: (value: Discount) => void;
}

/** A discount as a percentage or an amount; the button switches between the two. */
export function DiscountInput({ id, label, value, onChange }: DiscountInputProps) {
  const { symbol } = useCurrency();
  const isPercent = value.kind === "percent";
  return (
    <div className="flex gap-1">
      <Input
        id={id}
        className="h-8 min-w-14"
        inputMode="decimal"
        aria-label={label}
        aria-invalid={badDiscount(value)}
        placeholder="0"
        value={value.value}
        onChange={(e) => onChange({ ...value, value: e.target.value })}
      />
      <Button
        type="button"
        variant="outline"
        className="h-8 w-9 shrink-0 px-0"
        aria-label={`${label}: ${isPercent ? "percentage" : "amount"}, press to change`}
        onClick={() => onChange({ ...value, kind: isPercent ? "amount" : "percent" })}
      >
        {isPercent ? "%" : symbol}
      </Button>
    </div>
  );
}
