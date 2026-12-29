import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type { InventoryItem } from "@/types/api";

interface ItemDeleteDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  item: InventoryItem | null;
  onCompleted?: (action: "deleted" | "archived", item: InventoryItem) => void;
}

export function ItemDeleteDialog({
  open,
  onOpenChange,
  item,
  onCompleted,
}: ItemDeleteDialogProps) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [canFallback, setCanFallback] = useState(false);
  const isAdmin = hasPermission("items:force_delete");

  useEffect(() => {
    if (open) {
      setErrorMsg(null);
      setCanFallback(false);
    }
  }, [open, item?.id]);

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["items"] });
    queryClient.invalidateQueries({ queryKey: ["item"] });
    queryClient.invalidateQueries({ queryKey: ["barcodes"] });
    queryClient.invalidateQueries({ queryKey: ["boms"] });
    queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
    queryClient.invalidateQueries({ queryKey: ["movements"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["serials"] });
    queryClient.invalidateQueries({ queryKey: ["batches"] });
  };

  const deleteMut = useMutation<void, ApiError, boolean>({
    mutationFn: (force) =>
      apiRequest(`/items/${item!.id}${force ? "?force=true" : ""}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      const target = item!;
      invalidate();
      onOpenChange(false);
      onCompleted?.("deleted", target);
    },
    onError: (err) => {
      setErrorMsg(err.message);
      if (err.status === 409) {
        setCanFallback(true);
      }
    },
  });

  const archiveMut = useMutation<InventoryItem, ApiError>({
    mutationFn: () =>
      apiRequest<InventoryItem>(`/items/${item!.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: "archived" }),
      }),
    onSuccess: (updated) => {
      invalidate();
      onOpenChange(false);
      onCompleted?.("archived", updated);
    },
    onError: (err) => {
      setErrorMsg(err.message);
    },
  });

  if (!item) return null;

  return (
    <ConfirmDeleteDialog
      open={open}
      onOpenChange={onOpenChange}
      title={`Delete Item — ${item.sku}`}
      description={`Delete "${item.name}" permanently? If it has stock movements or BOM entries, you can archive it or (as Admin) force-delete the item and its setup history.`}
      error={errorMsg}
      isDeleting={deleteMut.isPending}
      onConfirm={() => {
        setErrorMsg(null);
        deleteMut.mutate(false);
      }}
      fallbackAction={
        canFallback
          ? {
              label: "Archive Instead",
              isPending: archiveMut.isPending,
              onClick: () => {
                setErrorMsg(null);
                archiveMut.mutate();
              },
            }
          : undefined
      }
      secondaryAction={
        canFallback && isAdmin
          ? {
              label: "Force Delete All",
              isPending: deleteMut.isPending,
              onClick: () => {
                setErrorMsg(null);
                deleteMut.mutate(true);
              },
            }
          : undefined
      }
    />
  );
}
