import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Navigate, useLocation } from "react-router-dom";

import { IdleSessionGuard } from "@/features/auth/IdleSessionGuard";
import {
  AUTH_QUERY_KEY,
  fetchSession,
  reasonFromCode,
  setSignOutReason,
  signOut,
} from "@/features/auth/session";
import type { ApiError } from "@/lib/api";
import type { AuthMeResponse } from "@/types/api";

export { AUTH_QUERY_KEY };

export function useAuth() {
  const queryClient = useQueryClient();

  // null after signing out.
  const meQuery = useQuery<AuthMeResponse | null, ApiError>({
    queryKey: AUTH_QUERY_KEY,
    queryFn: () => fetchSession(queryClient),
    retry: false,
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
    mustChangePassword: meQuery.data?.must_change_password ?? false,
    idleTimeoutMinutes: meQuery.data?.idle_timeout_minutes ?? null,
    // After a sign-out the cached answer is null; wait for a fresh one before redirecting.
    isLoading: meQuery.isLoading || (!meQuery.data && meQuery.isFetching),
    error: meQuery.error,
    hasPermission: (perm: string) => permissions.has(perm),
    logout: () => signOut(queryClient, null),
  };
}

export const CHANGE_PASSWORD_PATH = "/change-password";

/** Signed-in users only; a user who must change their password can only open that page. */
export function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { user, isLoading, mustChangePassword, idleTimeoutMinutes, error } = useAuth();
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
    // Opening the site with an old session: say why it ended (a first visit has no code).
    if (error?.code) setSignOutReason(reasonFromCode(error.code));
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }

  if (mustChangePassword && location.pathname !== CHANGE_PASSWORD_PATH) {
    return <Navigate to={CHANGE_PASSWORD_PATH} replace />;
  }

  return (
    <>
      {children}
      {idleTimeoutMinutes !== null && (
        <IdleSessionGuard idleTimeoutMinutes={idleTimeoutMinutes} />
      )}
    </>
  );
}
