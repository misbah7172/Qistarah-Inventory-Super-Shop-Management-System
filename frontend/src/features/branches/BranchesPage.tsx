import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Plus, Store, Users } from "lucide-react";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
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
import { LogoField } from "@/features/prints/LogoField";
import { PriceConflicts } from "@/features/prices/PriceDialogs";
import { ApiError, apiRequest } from "@/lib/api";
import type { Branch, PriceConflictList, User, UserBranchAssignment } from "@/types/api";

const BRANCHES_KEY = ["branches", "all"] as const;

interface BranchForm {
  code: string;
  name: string;
  name_bn: string;
  address: string;
  phone: string;
  invoice_prefix: string;
  vat_bin: string;
  price_lock: boolean;
  is_head_office: boolean;
  is_active: boolean;
}

const EMPTY_FORM: BranchForm = {
  code: "",
  name: "",
  name_bn: "",
  address: "",
  phone: "",
  invoice_prefix: "",
  vat_bin: "",
  price_lock: false,
  is_head_office: false,
  is_active: true,
};

function toForm(b: Branch): BranchForm {
  return {
    code: b.code,
    name: b.name,
    name_bn: b.name_bn ?? "",
    address: b.address ?? "",
    phone: b.phone ?? "",
    invoice_prefix: b.invoice_prefix ?? "",
    vat_bin: b.vat_bin ?? "",
    price_lock: b.price_lock,
    is_head_office: b.is_head_office,
    is_active: b.is_active,
  };
}

export function BranchesPage() {
  const { hasPermission, user: me } = useAuth();
  const queryClient = useQueryClient();
  const canManage = hasPermission("branches:manage");
  const canListUsers = hasPermission("users:manage");

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Branch | null>(null);
  const [form, setForm] = useState<BranchForm>(EMPTY_FORM);
  const [accessUser, setAccessUser] = useState<User | null>(null);

  const branchesQuery = useQuery<Branch[], ApiError>({
    queryKey: BRANCHES_KEY,
    queryFn: () => apiRequest<Branch[]>("/branches?include_inactive=true"),
  });

  const usersQuery = useQuery<User[], ApiError>({
    queryKey: ["users"],
    queryFn: () => apiRequest<User[]>("/users"),
    enabled: canManage && canListUsers,
  });

  const set = <K extends keyof BranchForm>(key: K, value: BranchForm[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
  };

  const openEdit = (b: Branch) => {
    setEditing(b);
    setForm(toForm(b));
    setFormOpen(true);
  };

  const saveMut = useMutation<Branch & Partial<PriceConflictList>, ApiError>({
    mutationFn: () => {
      const body: Record<string, unknown> = {
        code: form.code.trim(),
        name: form.name.trim(),
        name_bn: form.name_bn.trim() || null,
        address: form.address.trim() || null,
        phone: form.phone.trim() || null,
        invoice_prefix: form.invoice_prefix.trim() || null,
        vat_bin: form.vat_bin.trim() || null,
        price_lock: form.price_lock,
        is_active: form.is_active,
      };
      if (editing) {
        if (form.is_head_office && !editing.is_head_office) body.is_head_office = true;
        return apiRequest<Branch>(`/branches/${editing.id}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        });
      }
      body.is_head_office = form.is_head_office;
      return apiRequest<Branch>("/branches", { method: "POST", body: JSON.stringify(body) });
    },
    onSuccess: () => {
      setFormOpen(false);
      queryClient.invalidateQueries({ queryKey: ["branches"] });
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });

  const rows = branchesQuery.data ?? [];
  const unlocked = saveMut.data?.conflicts
    ? { conflicts: saveMut.data.conflicts, other_conflicts: saveMut.data.other_conflicts ?? 0 }
    : null;
  const editingHeadOffice = editing?.is_head_office ?? false;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <Store className="h-5 w-5" />
          Branches
        </h1>
        {canManage && (
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" />
            New Branch
          </Button>
        )}
      </div>

      {unlocked && unlocked.conflicts.length + unlocked.other_conflicts > 0 && (
        <Alert>
          The branch is saved.
          <PriceConflicts result={unlocked} />
        </Alert>
      )}
      {branchesQuery.isError && <Alert variant="destructive">{branchesQuery.error.message}</Alert>}

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Code</TableHead>
                <TableHead>Name</TableHead>
                <TableHead>Phone</TableHead>
                <TableHead>Invoice Prefix</TableHead>
                <TableHead>VAT BIN</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                    {branchesQuery.isLoading ? "Loading..." : "No branches."}
                  </TableCell>
                </TableRow>
              ) : (
                rows.map((b) => (
                  <TableRow key={b.id}>
                    <TableCell className="font-mono font-medium">{b.code}</TableCell>
                    <TableCell>
                      <div className="font-medium">{b.name}</div>
                      {b.name_bn && (
                        <div className="text-xs text-muted-foreground">{b.name_bn}</div>
                      )}
                    </TableCell>
                    <TableCell className="text-xs">{b.phone ?? "—"}</TableCell>
                    <TableCell className="font-mono text-xs">{b.invoice_prefix ?? "—"}</TableCell>
                    <TableCell className="font-mono text-xs">{b.vat_bin ?? "—"}</TableCell>
                    <TableCell>
                      <div className="flex flex-wrap gap-1">
                        {b.is_head_office && <Badge>Head office</Badge>}
                        {b.price_lock && <Badge variant="outline">Price lock</Badge>}
                        {!b.is_active && <Badge variant="outline">Inactive</Badge>}
                      </div>
                    </TableCell>
                    <TableCell className="text-right">
                      {canManage && (
                        <Button size="sm" variant="ghost" onClick={() => openEdit(b)}>
                          <Pencil className="h-3.5 w-3.5" />
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {canManage && canListUsers && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Users className="h-4 w-4" />
              User Access
            </CardTitle>
          </CardHeader>
          <CardContent className="p-0">
            {usersQuery.isError && (
              <Alert variant="destructive" className="m-4 w-auto">
                {usersQuery.error.message}
              </Alert>
            )}
            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead>User</TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead className="text-right">Branches</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(usersQuery.data ?? []).map((u) => (
                  <TableRow key={u.id}>
                    <TableCell>
                      <div className="font-medium">{u.full_name}</div>
                      <div className="text-xs text-muted-foreground">{u.username}</div>
                    </TableCell>
                    <TableCell className="text-xs">
                      {u.role.name}
                      {!u.is_active && (
                        <Badge variant="outline" className="ml-2">
                          Inactive
                        </Badge>
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <Button size="sm" variant="outline" onClick={() => setAccessUser(u)}>
                        Edit access
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}

      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{editing ? `Edit Branch — ${editing.code}` : "New Branch"}</DialogTitle>
          </DialogHeader>
          {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label>Code *</Label>
              <Input
                value={form.code}
                maxLength={16}
                onChange={(e) => set("code", e.target.value.toUpperCase())}
              />
            </div>
            <div className="space-y-1">
              <Label>Name *</Label>
              <Input value={form.name} onChange={(e) => set("name", e.target.value)} />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label>Bangla Name</Label>
              <Input value={form.name_bn} onChange={(e) => set("name_bn", e.target.value)} />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label>Address</Label>
              <Textarea value={form.address} onChange={(e) => set("address", e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Phone</Label>
              <Input value={form.phone} onChange={(e) => set("phone", e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Invoice Prefix</Label>
              <Input
                value={form.invoice_prefix}
                maxLength={16}
                onChange={(e) => set("invoice_prefix", e.target.value.toUpperCase())}
              />
            </div>
            <div className="space-y-1">
              <Label>VAT BIN</Label>
              <Input value={form.vat_bin} onChange={(e) => set("vat_bin", e.target.value)} />
            </div>
            <div className="flex flex-col justify-end gap-2 text-sm">
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.price_lock}
                  onChange={(e) => set("price_lock", e.target.checked)}
                />
                Price lock
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.is_head_office}
                  disabled={editingHeadOffice}
                  onChange={(e) => set("is_head_office", e.target.checked)}
                />
                Head office
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.is_active}
                  disabled={editingHeadOffice || form.is_head_office}
                  onChange={(e) => set("is_active", e.target.checked)}
                />
                Active
              </label>
            </div>
          </div>
          {editing ? (
            <LogoField
              url={`/branches/${editing.id}/logo`}
              logoId={editing.logo_id}
              label="Logo of this branch"
              hint="Only when it differs from the logo in Settings. Saved as soon as you choose it."
              onSaved={(logo_id) => {
                setEditing((b) => b && { ...b, logo_id });
                queryClient.invalidateQueries({ queryKey: ["branches"] });
              }}
            />
          ) : (
            <p className="text-xs text-muted-foreground">
              Save the branch first to give it a logo of its own.
            </p>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!form.code.trim() || !form.name.trim() || saveMut.isPending}
              onClick={() => saveMut.mutate()}
            >
              {saveMut.isPending ? "Saving..." : "Save Branch"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {accessUser && (
        <UserAccessDialog
          user={accessUser}
          branches={rows.filter((b) => b.is_active)}
          onClose={() => setAccessUser(null)}
          isSelf={accessUser.id === me?.id}
        />
      )}
    </div>
  );
}

function UserAccessDialog({
  user,
  branches,
  onClose,
  isSelf,
}: {
  user: User;
  branches: Branch[];
  onClose: () => void;
  isSelf: boolean;
}) {
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<string[] | null>(null);
  const [defaultId, setDefaultId] = useState<string | null>(null);

  const assignmentQuery = useQuery<UserBranchAssignment, ApiError>({
    queryKey: ["branches", "users", user.id],
    queryFn: () => apiRequest<UserBranchAssignment>(`/branches/users/${user.id}`),
  });

  const current = assignmentQuery.data;
  const activeIds = new Set(branches.map((b) => b.id));
  const ids = (selected ?? current?.branch_ids ?? []).filter((id) => activeIds.has(id));
  const def = defaultId ?? current?.default_branch_id ?? null;

  const toggle = (id: string, checked: boolean) => {
    const next = checked ? [...ids, id] : ids.filter((x) => x !== id);
    setSelected(next);
    if (!checked && def === id) setDefaultId(next[0] ?? null);
    if (checked && !def) setDefaultId(id);
  };

  const saveMut = useMutation<UserBranchAssignment, ApiError>({
    mutationFn: () =>
      apiRequest<UserBranchAssignment>(`/branches/users/${user.id}`, {
        method: "PUT",
        body: JSON.stringify({ branch_ids: ids, default_branch_id: def }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["branches", "users", user.id] });
      if (isSelf) queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
      onClose();
    },
  });

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Branch Access — {user.full_name}</DialogTitle>
        </DialogHeader>
        {assignmentQuery.isError && (
          <Alert variant="destructive">{assignmentQuery.error.message}</Alert>
        )}
        {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Branch</TableHead>
              <TableHead className="text-center">Access</TableHead>
              <TableHead className="text-center">Default</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {branches.map((b) => {
              const checked = ids.includes(b.id);
              return (
                <TableRow key={b.id}>
                  <TableCell>
                    <span className="font-mono">{b.code}</span>{" "}
                    <span className="text-muted-foreground">{b.name}</span>
                  </TableCell>
                  <TableCell className="text-center">
                    <input
                      type="checkbox"
                      aria-label={`Access to ${b.code}`}
                      checked={checked}
                      disabled={assignmentQuery.isLoading}
                      onChange={(e) => toggle(b.id, e.target.checked)}
                    />
                  </TableCell>
                  <TableCell className="text-center">
                    <input
                      type="radio"
                      name="default-branch"
                      aria-label={`Default branch ${b.code}`}
                      checked={def === b.id}
                      disabled={!checked}
                      onChange={() => setDefaultId(b.id)}
                    />
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={ids.length === 0 || !def || !ids.includes(def) || saveMut.isPending}
            onClick={() => saveMut.mutate()}
          >
            {saveMut.isPending ? "Saving..." : "Save Access"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
