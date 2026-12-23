import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Navigate, useLocation } from "react-router-dom";

import { ApiError, apiRequest } from "@/lib/api";
import { reconcileActiveBranch, setActiveBranch } from "@/lib/branch";
import type { AuthMeResponse } from "@/types/api";

export const AUTH_QUERY_KEY = ["auth", "me"] as const;

export function useAuth() {
  const queryClient = useQueryClient();

  const meQuery = useQuery<AuthMeResponse, ApiError>({
    queryKey: AUTH_QUERY_KEY,
    queryFn: async () => {
      const me = await apiRequest<AuthMeResponse>("/auth/me");
      reconcileActiveBranch(me);
      return me;
    },
    retry: false,
  });

  const logoutMutation = useMutation({
    mutationFn: () => apiRequest<void>("/auth/logout", { method: "POST" }),
    onSettled: () => {
      setActiveBranch(null);
      queryClient.setQueryData(AUTH_QUERY_KEY, null);
      queryClient.clear();
    },
  });

  const user = meQuery.data?.user ?? null;
  const branches = meQuery.data?.branches ?? [];
  const defaultBranchId = meQuery.data?.default_branch_id ?? null;
  const canViewAllBranches = meQuery.data?.can_view_all_branches ?? false;
  const permissions = new Set(meQuery.data?.permissions ?? []);

  return {
    user,
    permissions,
    branches,
    defaultBranchId,
    canViewAllBranches,
    isLoading: meQuery.isLoading,
    hasPermission: (perm: string) => permissions.has(perm),
    logout: () => logoutMutation.mutate(),
    isLoggingOut: logoutMutation.isPending,
  };
}

export function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { user, isLoading } = useAuth();
  const location = useLocation();

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background text-sm text-muted-foreground">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
        Verifying session...
      </div>
    );
  }

  if (!user) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }

  return <>{children}</>;
}
