import { useMutation } from "@tanstack/react-query";
import { useRef } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiRequest } from "@/lib/api";

interface LogoFieldProps {
  /** `/settings/logo` or `/branches/{id}/logo`. */
  url: string;
  logoId: string | null;
  label: string;
  hint: string;
  onSaved: (logoId: string | null) => void;
}

/** A logo is saved as soon as it is chosen. */
export function LogoField({ url, logoId, label, hint, onSaved }: LogoFieldProps) {
  const input = useRef<HTMLInputElement>(null);
  const id = url.replace(/\W+/g, "-");
  const save = useMutation<{ logo_id: string | null }, ApiError, File | null>({
    mutationFn: (file) => {
      if (!file) return apiRequest(url, { method: "DELETE" });
      const body = new FormData();
      body.append("file", file);
      return apiRequest(url, { method: "PUT", body });
    },
    onSuccess: (out) => onSaved(out.logo_id),
    onSettled: () => {
      // So the same file can be chosen again.
      if (input.current) input.current.value = "";
    },
  });
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      {save.isError && <Alert variant="destructive">{save.error.message}</Alert>}
      <div className="flex flex-wrap items-center gap-3">
        {logoId && (
          <img
            src={`/api/logos/${logoId}`}
            alt="Current logo"
            className="h-14 max-w-40 rounded border bg-white object-contain p-1"
          />
        )}
        <Input
          id={id}
          ref={input}
          type="file"
          accept="image/*"
          className="w-full max-w-xs"
          disabled={save.isPending}
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) save.mutate(file);
          }}
        />
        {logoId && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={save.isPending}
            onClick={() => save.mutate(null)}
          >
            Remove logo
          </Button>
        )}
      </div>
      <p className="text-xs text-muted-foreground">{save.isPending ? "Saving…" : hint}</p>
    </div>
  );
}
