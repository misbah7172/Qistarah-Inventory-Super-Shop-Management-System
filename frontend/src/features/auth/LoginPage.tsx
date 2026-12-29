import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { Navigate, useLocation } from "react-router-dom";
import { z } from "zod";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  getSignOutReason,
  sendSignOut,
  SIGN_OUT_MESSAGES,
  startSession,
  useSignOutStatus,
} from "@/features/auth/session";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type { AuthMeResponse } from "@/types/api";

const loginSchema = z.object({
  identifier: z.string().trim().min(1, "Username or email is required"),
  password: z.string().min(1, "Password is required"),
});

type LoginFormValues = z.infer<typeof loginSchema>;

export function LoginPage() {
  const location = useLocation();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const signOutStatus = useSignOutStatus();
  const signOutReason = getSignOutReason();
  const redirectTo =
    (location.state as { from?: string } | null)?.from || "/";

  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<LoginFormValues>({
    resolver: zodResolver(loginSchema),
  });

  const loginMutation = useMutation<AuthMeResponse, ApiError, LoginFormValues>({
    mutationFn: (values) =>
      apiRequest<AuthMeResponse>("/auth/login", {
        method: "POST",
        body: JSON.stringify(values),
      }),
    onSuccess: (data) => startSession(queryClient, data),
  });

  // Just signed in, here or in another tab, or opened /login while signed in.
  if (user) {
    return <Navigate to={redirectTo} replace />;
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-lg">Qistarah Inventory</CardTitle>
        </CardHeader>
        <CardContent>
          <form
            onSubmit={handleSubmit((values) => loginMutation.mutate(values))}
            className="space-y-4"
          >
            {signOutReason && !loginMutation.isError && (
              <Alert variant="warning">{SIGN_OUT_MESSAGES[signOutReason]}</Alert>
            )}
            {signOutStatus === "failed" && (
              <Alert variant="destructive" className="space-y-2">
                <p>
                  Sign-out did not finish on the server, so your last session may still be open
                  there. Please try again before you leave this computer.
                </p>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => void sendSignOut()}
                >
                  Try signing out again
                </Button>
              </Alert>
            )}
            {loginMutation.isError && (
              <Alert variant="destructive">{loginMutation.error.message}</Alert>
            )}

            <div className="space-y-1.5">
              <Label htmlFor="identifier">Username or Email</Label>
              <Input
                id="identifier"
                autoComplete="username"
                placeholder="Enter username or email"
                {...register("identifier")}
              />
              {errors.identifier && (
                <p className="text-xs text-destructive">{errors.identifier.message}</p>
              )}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete="current-password"
                {...register("password")}
              />
              {errors.password && (
                <p className="text-xs text-destructive">{errors.password.message}</p>
              )}
            </div>

            <Button
              type="submit"
              className="w-full"
              // A late sign-out answer would delete the cookies of a new sign-in.
              disabled={loginMutation.isPending || signOutStatus === "sending"}
            >
              {signOutStatus === "sending"
                ? "Signing out..."
                : loginMutation.isPending
                  ? "Signing in..."
                  : "Sign in"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
