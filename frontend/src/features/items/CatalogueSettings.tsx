/** Settings tabs for categories (two levels) and brands. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Trash2 } from "lucide-react";
import { useState } from "react";

import { categoryRows } from "@/components/common/CatalogueBits";
import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type { Brand, Category } from "@/types/api";

interface RowActionsProps {
  isActive: boolean;
  disabled: boolean;
  onEdit: () => void;
  onToggle: () => void;
  onDelete: () => void;
}

function RowActions({ isActive, disabled, onEdit, onToggle, onDelete }: RowActionsProps) {
  return (
    <TableCell className="text-right">
      <div className="inline-flex items-center gap-1">
        <Button size="sm" variant="ghost" onClick={onEdit}>
          <Pencil className="h-3.5 w-3.5" />
          Edit
        </Button>
        <Button size="sm" variant="ghost" disabled={disabled} onClick={onToggle}>
          {isActive ? "Deactivate" : "Activate"}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="text-destructive hover:text-destructive"
          onClick={onDelete}
          title="Delete if unused"
          aria-label="Delete if unused"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </Button>
      </div>
    </TableCell>
  );
}

function ActiveBadge({ isActive }: { isActive: boolean }) {
  return (
    <Badge variant={isActive ? "success" : "secondary"}>{isActive ? "Active" : "Inactive"}</Badge>
  );
}

/** Save / toggle / delete for a small master-data list at `path`. */
function useMasterData<T extends { id: string }>(path: string, queryKey: string) {
  const queryClient = useQueryClient();
  const [deleteTarget, setDeleteTarget] = useState<T | null>(null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: [queryKey] });
    void queryClient.invalidateQueries({ queryKey: ["items"] });
    void queryClient.invalidateQueries({ queryKey: ["item"] });
  };
  const save = useMutation<T, ApiError, { id: string | null; body: Record<string, unknown> }>({
    mutationFn: ({ id, body }) =>
      apiRequest<T>(id ? `${path}/${id}` : path, {
        method: id ? "PATCH" : "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: refresh,
  });
  const toggle = useMutation<T, ApiError, { id: string; is_active: boolean }>({
    mutationFn: ({ id, is_active }) =>
      apiRequest<T>(`${path}/${id}`, { method: "PATCH", body: JSON.stringify({ is_active }) }),
    onSuccess: () => {
      setDeleteTarget(null);
      refresh();
    },
  });
  const remove = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`${path}/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteTarget(null);
      refresh();
    },
  });
  const askDelete = (target: T) => {
    remove.reset();
    toggle.reset();
    setDeleteTarget(target);
  };
  return { save, toggle, remove, deleteTarget, setDeleteTarget, askDelete };
}

export function CategoriesTab() {
  const { hasPermission } = useAuth();
  const canWrite = hasPermission("categories:write");
  const [editing, setEditing] = useState<Category | null>(null);
  const [name, setName] = useState("");
  const [nameBn, setNameBn] = useState("");
  const [parentId, setParentId] = useState("");
  const data = useMasterData<Category>("/categories", "categories");

  const query = useQuery({
    queryKey: ["categories", "all"],
    queryFn: () => apiRequest<Category[]>("/categories?include_inactive=true"),
  });
  const categories = query.data ?? [];
  const hasChildren = Boolean(editing && categories.some((c) => c.parent_id === editing.id));

  const fill = (category: Category | null) => {
    data.save.reset();
    setEditing(category);
    setName(category?.name ?? "");
    setNameBn(category?.name_bn ?? "");
    setParentId(category?.parent_id ?? "");
  };

  return (
    <div className="space-y-4">
      {canWrite && (
        <Card>
          <CardHeader>
            <CardTitle>{editing ? `Edit Category — ${editing.name}` : "Add Category"}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            {data.save.isError && <Alert variant="destructive">{data.save.error.message}</Alert>}
            <form
              className="grid grid-cols-1 items-end gap-3 sm:grid-cols-4"
              onSubmit={(e) => {
                e.preventDefault();
                data.save.mutate(
                  {
                    id: editing?.id ?? null,
                    body: {
                      name: name.trim(),
                      name_bn: nameBn.trim() || null,
                      parent_id: parentId || null,
                    },
                  },
                  { onSuccess: () => fill(null) }
                );
              }}
            >
              <div className="space-y-1.5">
                <Label htmlFor="cat_name">Name</Label>
                <Input id="cat_name" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="cat_name_bn">Name (Bangla)</Label>
                <Input
                  id="cat_name_bn"
                  value={nameBn}
                  onChange={(e) => setNameBn(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="cat_parent">Parent category</Label>
                <Select
                  id="cat_parent"
                  value={parentId}
                  disabled={hasChildren}
                  title={hasChildren ? "This category has sub-categories" : undefined}
                  onChange={(e) => setParentId(e.target.value)}
                >
                  <option value="">None (top level)</option>
                  {categories
                    .filter(
                      (c) =>
                        !c.parent_id &&
                        c.id !== editing?.id &&
                        (c.is_active || c.id === parentId)
                    )
                    .map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))}
                </Select>
              </div>
              <div className="flex gap-2">
                <Button type="submit" disabled={!name.trim() || data.save.isPending}>
                  {editing ? "Save" : "Add"}
                </Button>
                {editing && (
                  <Button type="button" variant="outline" onClick={() => fill(null)}>
                    Cancel
                  </Button>
                )}
              </div>
            </form>
          </CardContent>
        </Card>
      )}

      {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
      {data.toggle.isError && !data.deleteTarget && (
        <Alert variant="destructive">{data.toggle.error.message}</Alert>
      )}
      <Card>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Name (Bangla)</TableHead>
                <TableHead>Slug</TableHead>
                <TableHead>Status</TableHead>
                {canWrite && <TableHead className="text-right">Actions</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {categoryRows(categories).map(({ category, isChild }) => (
                <TableRow key={category.id}>
                  <TableCell className={isChild ? "pl-10" : "font-medium"}>
                    {category.name}
                  </TableCell>
                  <TableCell>{category.name_bn ?? "—"}</TableCell>
                  <TableCell className="font-mono text-xs">{category.slug}</TableCell>
                  <TableCell>
                    <ActiveBadge isActive={category.is_active} />
                  </TableCell>
                  {canWrite && (
                    <RowActions
                      isActive={category.is_active}
                      disabled={data.toggle.isPending}
                      onEdit={() => fill(category)}
                      onToggle={() =>
                        data.toggle.mutate({ id: category.id, is_active: !category.is_active })
                      }
                      onDelete={() => data.askDelete(category)}
                    />
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <DeleteDialog
        data={data}
        title="Delete Category"
        description="Delete this category permanently? A category with items or sub-categories can only be deactivated."
      />
    </div>
  );
}

export function BrandsTab() {
  const { hasPermission } = useAuth();
  const canWrite = hasPermission("categories:write");
  const [editing, setEditing] = useState<Brand | null>(null);
  const [name, setName] = useState("");
  const data = useMasterData<Brand>("/brands", "brands");

  const query = useQuery({
    queryKey: ["brands", "all"],
    queryFn: () => apiRequest<Brand[]>("/brands?include_inactive=true"),
  });

  const fill = (brand: Brand | null) => {
    data.save.reset();
    setEditing(brand);
    setName(brand?.name ?? "");
  };

  return (
    <div className="space-y-4">
      {canWrite && (
        <Card>
          <CardHeader>
            <CardTitle>{editing ? `Edit Brand — ${editing.name}` : "Add Brand"}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            {data.save.isError && <Alert variant="destructive">{data.save.error.message}</Alert>}
            <form
              className="flex max-w-md gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                data.save.mutate(
                  { id: editing?.id ?? null, body: { name: name.trim() } },
                  { onSuccess: () => fill(null) }
                );
              }}
            >
              <Input
                aria-label="Brand name"
                placeholder="Enter brand name"
                maxLength={128}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
              <Button type="submit" disabled={!name.trim() || data.save.isPending}>
                {editing ? "Save" : "Add"}
              </Button>
              {editing && (
                <Button type="button" variant="outline" onClick={() => fill(null)}>
                  Cancel
                </Button>
              )}
            </form>
          </CardContent>
        </Card>
      )}

      {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
      {data.toggle.isError && !data.deleteTarget && (
        <Alert variant="destructive">{data.toggle.error.message}</Alert>
      )}
      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Brand</TableHead>
                <TableHead className="text-right">Items</TableHead>
                <TableHead>Status</TableHead>
                {canWrite && <TableHead className="text-right">Actions</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data?.length === 0 && (
                <TableRow>
                  <TableCell colSpan={4} className="py-6 text-center text-muted-foreground">
                    No brands yet.
                  </TableCell>
                </TableRow>
              )}
              {(query.data ?? []).map((brand) => (
                <TableRow key={brand.id}>
                  <TableCell className="font-medium">{brand.name}</TableCell>
                  <TableCell className="text-right font-mono text-sm">{brand.item_count}</TableCell>
                  <TableCell>
                    <ActiveBadge isActive={brand.is_active} />
                  </TableCell>
                  {canWrite && (
                    <RowActions
                      isActive={brand.is_active}
                      disabled={data.toggle.isPending}
                      onEdit={() => fill(brand)}
                      onToggle={() =>
                        data.toggle.mutate({ id: brand.id, is_active: !brand.is_active })
                      }
                      onDelete={() => data.askDelete(brand)}
                    />
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <DeleteDialog
        data={data}
        title="Delete Brand"
        description="Delete this brand permanently? A brand used by items can only be deactivated."
      />
    </div>
  );
}

function DeleteDialog<T extends { id: string; name: string }>({
  data,
  title,
  description,
}: {
  data: ReturnType<typeof useMasterData<T>>;
  title: string;
  description: string;
}) {
  const { deleteTarget: target, setDeleteTarget, remove, toggle } = data;
  return (
    <ConfirmDeleteDialog
      open={Boolean(target)}
      onOpenChange={(open) => !open && setDeleteTarget(null)}
      title={`${title} — ${target?.name ?? ""}`}
      description={description}
      error={toggle.error?.message ?? remove.error?.message ?? null}
      isDeleting={remove.isPending}
      onConfirm={() => target && remove.mutate(target.id)}
      fallbackAction={
        target && remove.error?.status === 409
          ? {
              label: "Deactivate Instead",
              isPending: toggle.isPending,
              onClick: () => toggle.mutate({ id: target.id, is_active: false }),
            }
          : undefined
      }
    />
  );
}
