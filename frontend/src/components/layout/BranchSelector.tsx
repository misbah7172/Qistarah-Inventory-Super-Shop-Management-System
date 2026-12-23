import { useQueryClient } from "@tanstack/react-query";
import { Store } from "lucide-react";
import { useState } from "react";

import { Select } from "@/components/ui/select";
import { useAuth } from "@/features/auth/useAuth";
import { ALL_BRANCHES, getActiveBranch, switchActiveBranch } from "@/lib/branch";

export function BranchSelector() {
  const queryClient = useQueryClient();
  const { branches, defaultBranchId, canViewAllBranches } = useAuth();
  const [selected, setSelected] = useState<string | null>(() => getActiveBranch());

  if (branches.length <= 1 && !canViewAllBranches) return null;

  const value = selected ?? defaultBranchId ?? "";

  return (
    <label className="flex items-center gap-1.5" title="Active branch">
      <Store className="h-4 w-4 text-muted-foreground" />
      <span className="sr-only">Active branch</span>
      <Select
        className="h-8 w-40 text-xs"
        value={value}
        onChange={(e) => {
          const next = e.target.value;
          setSelected(next);
          switchActiveBranch(queryClient, next);
        }}
      >
        {canViewAllBranches && <option value={ALL_BRANCHES}>All branches</option>}
        {branches.map((b) => (
          <option key={b.id} value={b.id}>
            {b.code} · {b.name}
          </option>
        ))}
      </Select>
    </label>
  );
}
