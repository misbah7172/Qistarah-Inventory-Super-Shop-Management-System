import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { useNavigate } from "react-router-dom";
import { z } from "zod";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { startSession } from "@/features/auth/session";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type { AuthMeResponse } from "@/types/api";

const schema = z
  .object({
    current_password: z.string().min(1, "Enter your current password"),
    new_password: z
      .string()
      .min(8, "Use at least 8 characters")
      .max(128, "Use at most 128 characters"),
    confirm_password: z.string().min(1, "Type the new password again"),
  })
  .refine((v) => v.new_password === v.confirm_password, {
    path: ["confirm_password"],
    message: "The two new passwords are not the same",
  })
  .refine((v) => v.new_password !== v.current_password, {
    path: ["new_password"],
    message: "The new password must be different from the current one",
  });

type FormValues = z.infer<typeof schema>;

const FIELDS = [
  { name: "current_password", label: "Current password", autoComplete: "current-password" },
  { name: "new_password", label: "New password", autoComplete: "new-password" },
  { name: "confirm_password", label: "New password again", autoComplete: "new-password" },
] as const;

export function ChangePasswordPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { user, mustChangePassword, logout } = useAuth();
  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<FormValues>({ resolver: zodResolver(schema) });

  const changeMutation = useMutation<AuthMeResponse, ApiError, FormValues>({
    mutationFn: ({ current_password, new_password }) =>
      apiRequest<AuthMeResponse>("/auth/change-password", {
        method: "POST",
        body: JSON.stringify({ current_password, new_password }),
      }),
    onSuccess: (me) => {
      startSession(queryClient, me);
      navigate("/", { replace: true });
    },
  });

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-lg">Change password</CardTitle>
        </CardHeader>
        <CardContent>
          <form
            onSubmit={handleSubmit((values) => changeMutation.mutate(values))}
            className="space-y-4"
          >
            {mustChangePassword && (
              <Alert variant="warning">
                Please choose your own password before you continue.
              </Alert>
            )}
            {changeMutation.isError && (
              <Alert variant="destructive">{changeMutation.error.message}</Alert>
            )}
            {/* Lets password managers save the new password under the right account. */}
            <input
              type="text"
              name="username"
              autoComplete="username"
              value={user?.username ?? ""}
              readOnly
              hidden
            />
            {FIELDS.map(({ name, label, autoComplete }) => (
              <div key={name} className="space-y-1.5">
                <Label htmlFor={name}>{label}</Label>
                <Input
                  id={name}
                  type="password"
                  autoComplete={autoComplete}
                  {...register(name)}
                />
                {errors[name] && (
                  <p className="text-xs text-destructive">{errors[name]?.message}</p>
                )}
              </div>
            ))}
            <p className="text-xs text-muted-foreground">
              Your other devices will be signed out.
            </p>
            <Button type="submit" className="w-full" disabled={changeMutation.isPending}>
              {changeMutation.isPending ? "Saving..." : "Save new password"}
            </Button>
            {mustChangePassword ? (
              <Button
                type="button"
                variant="outline"
                className="w-full"
                onClick={logout}
              >
                Sign out
              </Button>
            ) : (
              <Button
                type="button"
                variant="outline"
                className="w-full"
                onClick={() => navigate("/")}
              >
                Cancel
              </Button>
            )}
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
