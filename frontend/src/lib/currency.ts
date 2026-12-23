import { useQuery } from "@tanstack/react-query";

import { apiRequest } from "@/lib/api";
import type { SystemSetting } from "@/types/api";

export function useCurrency(): { code: string; symbol: string; companyName: string } {
  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: () => apiRequest<SystemSetting>("/settings"),
    staleTime: 60_000,
  });

  return {
    code: settingsQuery.data?.currency_code ?? "USD",
    symbol: settingsQuery.data?.currency_symbol ?? "$",
    companyName: settingsQuery.data?.company_name ?? "Qistarah Inventory",
  };
}
