import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiRequest } from "@/lib/api";

/** How long after the sale goods come back. Empty = no limit. */
export function ReturnDaysCard({ days, canEdit }: { days: number | null; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const saved = days === null ? "" : String(days);
  const [typed, setTyped] = useState<string | null>(null);
  const value = (typed ?? saved).trim();
  const valid = value === "" || (/^\d{1,4}$/.test(value) && Number(value) <= 3650);
  const mut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest("/settings/return-days", {
        method: "PUT",
        body: JSON.stringify({ return_days: value === "" ? null : Number(value) }),
      }),
    onSuccess: async () => {
      await Promise.all(
        [["settings"], ["audit-logs"]].map((queryKey) =>
          queryClient.invalidateQueries({ queryKey })
        )
      );
      setTyped(null);
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Returns</CardTitle>
        <CardDescription>
          Customers can bring goods back for this many days after the sale. After that only the owner
          or the Super Admin can approve it. Leave it empty for no limit.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        <div className="flex flex-wrap items-end gap-2">
          <div className="space-y-1.5">
            <Label htmlFor="return-days">Days for returns</Label>
            <Input
              id="return-days"
              inputMode="numeric"
              className="w-36"
              placeholder="No limit"
              disabled={!canEdit}
              value={typed ?? saved}
              onChange={(e) => setTyped(e.target.value)}
            />
          </div>
          {canEdit && (
            <Button
              disabled={!valid || value === saved || mut.isPending}
              onClick={() => mut.mutate()}
            >
              {mut.isPending ? "Saving..." : "Save days"}
            </Button>
          )}
        </div>
        {!valid && (
          <p className="text-sm text-destructive">Enter a whole number from 0 to 3650.</p>
        )}
      </CardContent>
    </Card>
  );
}
