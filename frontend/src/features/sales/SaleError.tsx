import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/features/auth/useAuth";
import type { ApiError } from "@/lib/api";

const BELOW_MIN_PRICE = "below_min_price";

interface SaleErrorProps {
  error: ApiError | null;
  pending: boolean;
  /** Sends the same request again with the reason. */
  onApprove: (reason: string) => void;
}

/** Error of a sales form. Below the minimum price, a user who may do so can approve it here. */
export function SaleError({ error, pending, onApprove }: SaleErrorProps) {
  const { hasPermission } = useAuth();
  const [reason, setReason] = useState("");
  if (!error) return null;
  const canApprove =
    error.code === BELOW_MIN_PRICE && hasPermission("sales:min_price_override");
  return (
    <Alert variant="destructive">
      <p>{error.message}</p>
      {canApprove && (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <Input
            aria-label="Reason for selling below the minimum price"
            className="h-8 min-w-48 flex-1 text-foreground"
            placeholder="Reason"
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          <Button
            type="button"
            size="sm"
            variant="destructive"
            disabled={reason.trim().length < 3 || pending}
            onClick={() => onApprove(reason.trim())}
          >
            Approve this price
          </Button>
        </div>
      )}
    </Alert>
  );
}
