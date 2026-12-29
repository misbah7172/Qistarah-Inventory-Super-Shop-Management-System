import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";

/** Only the Super Admin sees and changes this; the server checks the role too. */
export function ShopDayCard({ endsAt }: { endsAt: string }) {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const saved = endsAt.slice(0, 5);
  const [typed, setTyped] = useState<string | null>(null);
  const value = typed ?? saved;
  const valid = /^\d\d:\d\d$/.test(value) && value <= "12:00";
  const mut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest("/settings/shop-day", {
        method: "PUT",
        body: JSON.stringify({ shop_day_ends_at: value }),
      }),
    onSuccess: async () => {
      await Promise.all(
        [["settings"], ["cash"], ["audit-logs"]].map((queryKey) =>
          queryClient.invalidateQueries({ queryKey })
        )
      );
      setTyped(null);
    },
  });
  if (user?.role.code !== "super_admin") return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Shop Day</CardTitle>
        <CardDescription>
          Sales with a cash drawer before this time still count for the day before. Choose 00:00 to
          end the day at midnight. A change counts at once, also for drawers that are open now.
          Saved sales keep their date.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        <div className="flex flex-wrap items-end gap-2">
          <div className="space-y-1.5">
            <Label htmlFor="shop-day-ends">Shop day ends at</Label>
            <Input
              id="shop-day-ends"
              type="time"
              max="12:00"
              className="w-36"
              value={value}
              onChange={(e) => setTyped(e.target.value)}
            />
          </div>
          <Button
            disabled={!valid || value === saved || mut.isPending}
            onClick={() => mut.mutate()}
          >
            {mut.isPending ? "Saving..." : "Save time"}
          </Button>
        </div>
        {!valid && (
          <p className="text-sm text-destructive">Choose a time from midnight to 12 noon.</p>
        )}
      </CardContent>
    </Card>
  );
}
