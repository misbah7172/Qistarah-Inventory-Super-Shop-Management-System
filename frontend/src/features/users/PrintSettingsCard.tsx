import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { LogoField } from "@/features/prints/LogoField";
import { ApiError, apiRequest } from "@/lib/api";
import type { PrintLanguage, SystemSetting } from "@/types/api";

/** Language, Bangla shop name and logo of receipts, invoices and return slips. */
export function PrintSettingsCard({ saved }: { saved: SystemSetting }) {
  const queryClient = useQueryClient();
  const [typed, setTyped] = useState<{ language?: PrintLanguage; name?: string }>({});
  const language = typed.language ?? saved.print_language;
  const name = typed.name ?? saved.company_name_bn ?? "";
  const changed =
    language !== saved.print_language || name.trim() !== (saved.company_name_bn ?? "");
  const refresh = () =>
    Promise.all(
      [["settings"], ["audit-logs"]].map((queryKey) => queryClient.invalidateQueries({ queryKey }))
    );
  const mut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest("/settings", {
        method: "PATCH",
        body: JSON.stringify({ print_language: language, company_name_bn: name.trim() || null }),
      }),
    onSuccess: async () => {
      await refresh();
      setTyped({});
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Receipts and invoices</CardTitle>
        <CardDescription>
          The address, phone and BIN on the paper are those of the branch (see Branches). In Bangla,
          products, offers and payment methods print with their Bangla name when they have one.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="print-language">Language on the paper</Label>
            <Select
              id="print-language"
              className="w-48"
              value={language}
              onChange={(e) =>
                setTyped((t) => ({ ...t, language: e.target.value as PrintLanguage }))
              }
            >
              <option value="en">English</option>
              <option value="bn">Bangla</option>
              <option value="both">English and Bangla</option>
            </Select>
          </div>
          <div className="min-w-48 flex-1 space-y-1.5 sm:max-w-xs">
            <Label htmlFor="company-name-bn">Shop name in Bangla</Label>
            <Input
              id="company-name-bn"
              maxLength={128}
              value={name}
              onChange={(e) => setTyped((t) => ({ ...t, name: e.target.value }))}
            />
          </div>
          <Button disabled={!changed || mut.isPending} onClick={() => mut.mutate()}>
            {mut.isPending ? "Saving..." : "Save"}
          </Button>
        </div>
        <LogoField
          url="/settings/logo"
          logoId={saved.logo_id}
          label="Logo"
          hint="Printed on top. A branch can have its own, see Branches. Dark on white prints best."
          onSaved={() => void refresh()}
        />
      </CardContent>
    </Card>
  );
}
