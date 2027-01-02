import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Lock, Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
import { Textarea } from "@/components/ui/textarea";
import { AUTH_QUERY_KEY, useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import {
  COST_BEARING_PERMISSIONS,
  COSTS_PERMISSION,
  costBearingWithoutCosts,
} from "@/lib/costs";
import type { PermissionModule, Role, RoleDataScope, RoleInput } from "@/types/api";

const ROLES_KEY = ["roles"] as const;
const SUPER_ADMIN = "super_admin";

const SCOPE_LABELS: Record<RoleDataScope, string> = {
  all: "All branches (goes with 'Work across all branches')",
  assigned: "Assigned branches",
  single: "Default branch only",
};

interface RoleForm {
  code: string;
  name: string;
  name_bn: string;
  description: string;
  is_active: boolean;
  data_scope: RoleDataScope;
  max_line_discount_pct: string;
  max_invoice_discount_pct: string;
  max_discount_amount: string;
  single_active_session: boolean;
  permissions: Set<string>;
}

const EMPTY_FORM: RoleForm = {
  code: "",
  name: "",
  name_bn: "",
  description: "",
  is_active: true,
  data_scope: "assigned",
  max_line_discount_pct: "",
  max_invoice_discount_pct: "",
  max_discount_amount: "",
  single_active_session: false,
  permissions: new Set(),
};

function toForm(r: Role): RoleForm {
  return {
    code: r.code,
    name: r.name,
    name_bn: r.name_bn ?? "",
    description: r.description ?? "",
    is_active: r.is_active,
    data_scope: r.data_scope,
    max_line_discount_pct: r.max_line_discount_pct ?? "",
    max_invoice_discount_pct: r.max_invoice_discount_pct ?? "",
    max_discount_amount: r.max_discount_amount ?? "",
    single_active_session: r.single_active_session,
    permissions: new Set(r.permissions),
  };
}

function humanize(value: string): string {
  return value.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

export function RolesPage() {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canManage = hasPermission("roles:manage");

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Role | null>(null);
  const [form, setForm] = useState<RoleForm>(EMPTY_FORM);
  const [deleting, setDeleting] = useState<Role | null>(null);

  const rolesQuery = useQuery<Role[], ApiError>({
    queryKey: ROLES_KEY,
    queryFn: () => apiRequest<Role[]>("/roles"),
    enabled: canManage,
  });

  const catalogueQuery = useQuery<PermissionModule[], ApiError>({
    queryKey: ["permissions", "catalogue"],
    queryFn: () => apiRequest<PermissionModule[]>("/permissions"),
    enabled: canManage,
    staleTime: Infinity,
  });

  const readOnly = editing?.code === SUPER_ADMIN;
  // Cost-bearing permissions need costs:read on the same role (the backend rejects with 422;
  // deactivating an existing role is still allowed).
  const costConflict = costBearingWithoutCosts(form.permissions);
  const costBlocked = costConflict.length > 0 && (!editing || form.is_active);

  const set = <K extends keyof RoleForm>(key: K, value: RoleForm[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  const togglePermissions = (codes: string[], on: boolean) =>
    setForm((f) => {
      const next = new Set(f.permissions);
      for (const c of codes) {
        if (on) next.add(c);
        else next.delete(c);
      }
      // Data scope "all" and branches:all go together (the backend rejects a mismatch).
      let scope = f.data_scope;
      if (codes.includes("branches:all")) {
        scope = on ? "all" : scope === "all" ? "assigned" : scope;
      }
      return { ...f, permissions: next, data_scope: scope };
    });

  const openCreate = () => {
    setEditing(null);
    setForm({ ...EMPTY_FORM, permissions: new Set() });
    setFormOpen(true);
  };

  const openEdit = (r: Role) => {
    setEditing(r);
    setForm(toForm(r));
    setFormOpen(true);
  };

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ROLES_KEY });
    queryClient.invalidateQueries({ queryKey: ["users"] });
    // The signed-in user's own role may have changed.
    queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
  };

  const saveMut = useMutation<Role, ApiError>({
    mutationFn: () => {
      const body: RoleInput = {
        name: form.name.trim(),
        name_bn: form.name_bn.trim() || null,
        description: form.description.trim() || null,
        max_line_discount_pct: form.max_line_discount_pct.trim() || null,
        max_invoice_discount_pct: form.max_invoice_discount_pct.trim() || null,
        max_discount_amount: form.max_discount_amount.trim() || null,
        single_active_session: form.single_active_session,
      };
      if (!readOnly) {
        body.is_active = form.is_active;
        body.data_scope = form.data_scope;
        body.permissions = [...form.permissions].sort();
      }
      if (editing) {
        return apiRequest<Role>(`/roles/${editing.id}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        });
      }
      body.code = form.code.trim().toLowerCase();
      return apiRequest<Role>("/roles", { method: "POST", body: JSON.stringify(body) });
    },
    onSuccess: () => {
      setFormOpen(false);
      invalidate();
    },
  });

  const deleteMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest<void>(`/roles/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleting(null);
      invalidate();
    },
  });

  if (!canManage) {
    return <Alert variant="destructive">You do not have permission to manage roles.</Alert>;
  }

  const rows = rolesQuery.data ?? [];
  const modules = catalogueQuery.data ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <ShieldCheck className="h-5 w-5" />
          Roles &amp; Permissions
        </h1>
        <Button onClick={openCreate}>
          <Plus className="h-4 w-4" />
          New Role
        </Button>
      </div>

      {rolesQuery.isError && <Alert variant="destructive">{rolesQuery.error.message}</Alert>}

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Role</TableHead>
                <TableHead>Code</TableHead>
                <TableHead>Data scope</TableHead>
                <TableHead className="text-right">Permissions</TableHead>
                <TableHead className="text-right">Users</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                    {rolesQuery.isLoading ? "Loading..." : "No roles."}
                  </TableCell>
                </TableRow>
              ) : (
                rows.map((r) => (
                  <TableRow key={r.id}>
                    <TableCell>
                      <div className="font-medium">{r.name}</div>
                      {r.name_bn && (
                        <div className="text-xs text-muted-foreground">{r.name_bn}</div>
                      )}
                      {r.description && (
                        <div className="text-xs text-muted-foreground">{r.description}</div>
                      )}
                    </TableCell>
                    <TableCell className="font-mono text-xs">{r.code}</TableCell>
                    <TableCell className="text-xs">{SCOPE_LABELS[r.data_scope]}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.permissions.length}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.user_count}</TableCell>
                    <TableCell>
                      <div className="flex flex-wrap gap-1">
                        {r.is_system && <Badge>System</Badge>}
                        {!r.is_active && <Badge variant="outline">Inactive</Badge>}
                        {r.single_active_session && <Badge variant="outline">One device</Badge>}
                      </div>
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end gap-1">
                        <Button variant="ghost" size="sm" onClick={() => openEdit(r)}>
                          {r.code === SUPER_ADMIN ? (
                            <Lock className="h-4 w-4" />
                          ) : (
                            <Pencil className="h-4 w-4" />
                          )}
                          {r.code === SUPER_ADMIN ? "View" : "Edit"}
                        </Button>
                        {!r.is_system && (
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => {
                              deleteMut.reset();
                              setDeleting(r);
                            }}
                          >
                            <Trash2 className="h-4 w-4" />
                            Delete
                          </Button>
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent className="max-h-[90vh] max-w-4xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {editing ? `${readOnly ? "View" : "Edit"} Role — ${editing.name}` : "New Role"}
            </DialogTitle>
          </DialogHeader>
          {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
          {readOnly && (
            <Alert>
              The Super Admin role always holds every permission; only its name, description,
              discount limits and the one-device rule can be changed.
            </Alert>
          )}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label>Code *</Label>
              <Input
                value={form.code}
                disabled={editing !== null}
                placeholder="e.g. senior_cashier"
                onChange={(e) => set("code", e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Name *</Label>
              <Input value={form.name} onChange={(e) => set("name", e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Bangla Name</Label>
              <Input value={form.name_bn} onChange={(e) => set("name_bn", e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Data scope</Label>
              <Select
                value={form.data_scope}
                disabled={readOnly}
                onChange={(e) => set("data_scope", e.target.value as RoleDataScope)}
              >
                {(Object.keys(SCOPE_LABELS) as RoleDataScope[]).map((s) => (
                  <option key={s} value={s}>
                    {SCOPE_LABELS[s]}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label>Description</Label>
              <Textarea
                value={form.description}
                onChange={(e) => set("description", e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Max line discount %</Label>
              <Input
                inputMode="decimal"
                value={form.max_line_discount_pct}
                onChange={(e) => set("max_line_discount_pct", e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Max invoice discount %</Label>
              <Input
                inputMode="decimal"
                value={form.max_invoice_discount_pct}
                onChange={(e) => set("max_invoice_discount_pct", e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Max discount amount</Label>
              <Input
                inputMode="decimal"
                value={form.max_discount_amount}
                onChange={(e) => set("max_discount_amount", e.target.value)}
              />
              <p className="text-xs text-muted-foreground">
                At the counter. Empty means no limit. A discount above the limit needs the approval of a
                manager or the owner.
              </p>
            </div>
            <div className="flex flex-col justify-end gap-2 text-sm">
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.is_active}
                  disabled={readOnly}
                  onChange={(e) => set("is_active", e.target.checked)}
                />
                Active
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.single_active_session}
                  onChange={(e) => set("single_active_session", e.target.checked)}
                />
                Allow only one signed-in device per user
              </label>
            </div>
          </div>

          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">
                Permissions ({form.permissions.size})
              </h3>
              <span className="text-xs text-muted-foreground">
                <Badge variant="outline" className="mr-1">
                  Sensitive
                </Badge>
                grant with care
              </span>
            </div>
            {catalogueQuery.isError && (
              <Alert variant="destructive">{catalogueQuery.error.message}</Alert>
            )}
            {costConflict.length > 0 && (
              <Alert variant={costBlocked ? "destructive" : "warning"}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    {costConflict.join(", ")} show vendor purchase prices, so the role also needs
                    &quot;View cost prices and margins&quot; ({COSTS_PERMISSION}). Add it or
                    remove those permissions to save.
                  </span>
                  {!readOnly && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => togglePermissions([COSTS_PERMISSION], true)}
                    >
                      Add {COSTS_PERMISSION}
                    </Button>
                  )}
                </div>
              </Alert>
            )}
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {modules.map((m) => {
                const codes = m.permissions.map((p) => p.code);
                const checked = codes.filter((c) => form.permissions.has(c)).length;
                const all = checked === codes.length;
                return (
                  <div key={m.module} className="rounded-md border p-3">
                    <label className="mb-2 flex cursor-pointer items-center gap-2 text-sm font-medium">
                      <input
                        type="checkbox"
                        checked={all}
                        disabled={readOnly}
                        ref={(el) => {
                          if (el) el.indeterminate = checked > 0 && !all;
                        }}
                        onChange={(e) => togglePermissions(codes, e.target.checked)}
                      />
                      {humanize(m.module)}
                      <span className="text-xs font-normal text-muted-foreground">
                        {checked}/{codes.length}
                      </span>
                    </label>
                    <div className="space-y-1 pl-5">
                      {m.permissions.map((p) => (
                        <label
                          key={p.code}
                          className="flex cursor-pointer items-center gap-2 text-xs"
                          title={p.code}
                        >
                          <input
                            type="checkbox"
                            checked={form.permissions.has(p.code)}
                            disabled={readOnly}
                            onChange={(e) => togglePermissions([p.code], e.target.checked)}
                          />
                          <span>
                            {p.label_en}
                            {p.label_bn && (
                              <span className="ml-1 text-muted-foreground">({p.label_bn})</span>
                            )}
                          </span>
                          {p.sensitive && (
                            <Badge variant="outline" className="px-1 py-0 text-[10px]">
                              Sensitive
                            </Badge>
                          )}
                          {COST_BEARING_PERMISSIONS.has(p.code) && (
                            <Badge
                              variant="outline"
                              className="px-1 py-0 text-[10px]"
                              title={`Shows vendor purchase prices: requires ${COSTS_PERMISSION}`}
                            >
                              Needs costs
                            </Badge>
                          )}
                        </label>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                !form.name.trim() ||
                (!editing && !form.code.trim()) ||
                costBlocked ||
                saveMut.isPending
              }
              onClick={() => saveMut.mutate()}
            >
              {saveMut.isPending ? "Saving..." : "Save Role"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={`Delete role ${deleting?.name ?? ""}?`}
        description="Roles held by users cannot be deleted; reassign those users first."
        error={deleteMut.error?.message ?? null}
        isDeleting={deleteMut.isPending}
        onConfirm={() => deleting && deleteMut.mutate(deleting.id)}
      />
    </div>
  );
}
