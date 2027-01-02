import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { connected } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import type { PosApproval } from "@/types/api";

/** What still needs a second person, or who approved it. */
export function ApprovalNotice({
  needs,
  given,
  what,
}: {
  needs: string[];
  given: PosApproval | null;
  what: string;
}) {
  if (needs.length === 0) return null;
  return (
    <Alert variant={given ? "default" : "warning"}>
      {given ? (
        <p>Approved by {given.approved_by_name}.</p>
      ) : (
        <>
          <p className="font-medium">A manager must approve {what}:</p>
          <NeedList needs={needs} />
        </>
      )}
    </Alert>
  );
}

function NeedList({ needs }: { needs: string[] }) {
  return (
    <ul className="list-disc pl-5 text-sm">
      {needs.map((text) => (
        <li key={text}>{text}</li>
      ))}
    </ul>
  );
}

interface ApprovalDialogProps {
  /** "this bill", "this return" */
  what: string;
  needs: string[];
  path: string;
  body: Record<string, unknown>;
  onClose: () => void;
  onApproved: (approval: PosApproval) => void;
}

/** A second person types their own password; the cashier stays signed in. */
export function ApprovalDialog({
  what,
  needs,
  path,
  body,
  onClose,
  onApproved,
}: ApprovalDialogProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const askMut = useMutation<PosApproval, Error>({
    mutationFn: () =>
      connected(
        apiRequest<PosApproval>(path, {
          method: "POST",
          body: JSON.stringify({ ...body, username: username.trim(), password }),
        })
      ),
    onSuccess: onApproved,
    onError: () => setPassword(""),
  });
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Approve {what}</DialogTitle>
        </DialogHeader>
        <form
          className="space-y-3"
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            askMut.mutate();
          }}
        >
          <NeedList needs={needs} />
          <p className="text-sm text-muted-foreground">
            A manager or the owner types their own username and password. It counts for {what} only.
          </p>
          <div className="space-y-1">
            <Label htmlFor="approver-name">Username</Label>
            <Input
              id="approver-name"
              autoFocus
              autoComplete="off"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="approver-password">Password</Label>
            <Input
              id="approver-password"
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          {askMut.error && <Alert variant="destructive">{askMut.error.message}</Alert>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!username.trim() || !password || askMut.isPending}>
              {askMut.isPending ? "Checking…" : "Approve"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
