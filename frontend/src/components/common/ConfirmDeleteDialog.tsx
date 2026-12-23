import { AlertTriangle, Archive, Trash2 } from "lucide-react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

interface ConfirmDeleteDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  confirmLabel?: string;
  error?: string | null;
  isDeleting?: boolean;
  onConfirm: () => void;
  fallbackAction?: {
    label: string;
    isPending?: boolean;
    onClick: () => void;
  };
  secondaryAction?: {
    label: string;
    isPending?: boolean;
    onClick: () => void;
  };
}

export function ConfirmDeleteDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = "Delete",
  error,
  isDeleting = false,
  onConfirm,
  fallbackAction,
  secondaryAction,
}: ConfirmDeleteDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-destructive" />
            {title}
          </DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>

        {error && <Alert variant="destructive">{error}</Alert>}

        <DialogFooter className="flex-wrap">
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          {fallbackAction && (
            <Button
              variant="secondary"
              disabled={fallbackAction.isPending}
              onClick={fallbackAction.onClick}
            >
              <Archive className="h-3.5 w-3.5" />
              {fallbackAction.isPending ? "Working..." : fallbackAction.label}
            </Button>
          )}
          {secondaryAction && (
            <Button
              variant="destructive"
              disabled={secondaryAction.isPending}
              onClick={secondaryAction.onClick}
            >
              <Trash2 className="h-3.5 w-3.5" />
              {secondaryAction.isPending ? "Force Deleting..." : secondaryAction.label}
            </Button>
          )}
          {!secondaryAction && (
            <Button variant="destructive" disabled={isDeleting} onClick={onConfirm}>
              <Trash2 className="h-3.5 w-3.5" />
              {isDeleting ? "Deleting..." : confirmLabel}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
