import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";

import { refreshEntityLists } from "@/components/common/QuickAddEntity";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AUTH_QUERY_KEY, CHANGE_PASSWORD_PATH, useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type {
  Account,
  AuditLog,
  Category,
  Location,
  LocationType,
  Role,
  SystemSetting,
  User,
} from "@/types/api";

export function SettingsPage() {
  const { hasPermission, user: currentUser } = useAuth();
  const queryClient = useQueryClient();

  const canManageUsers = hasPermission("users:manage");
  const canManageSettings = hasPermission("settings:manage");
  const canWriteLocations = hasPermission("locations:write");
  const canWriteCategories = hasPermission("categories:write");
  const canReadAudit = hasPermission("audit:read");

  // Forms state
  const [locCode, setLocCode] = useState("");
  const [locName, setLocName] = useState("");
  const [locType, setLocType] = useState<LocationType>("rack");

  const [catName, setCatName] = useState("");

  const [newUsername, setNewUsername] = useState("");
  const [newEmail, setNewEmail] = useState("");
  const [newFullName, setNewFullName] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newRoleId, setNewRoleId] = useState("");

  const [resetTarget, setResetTarget] = useState<User | null>(null);
  const [resetPassword, setResetPassword] = useState("");

  const [idleMinutes, setIdleMinutes] = useState("30");
  const [singleSession, setSingleSession] = useState(false);

  const [companyName, setCompanyName] = useState("");
  const [cmPrefix, setCmPrefix] = useState("");
  const [fdPrefix, setFdPrefix] = useState("");
  const [currencyCode, setCurrencyCode] = useState("USD");
  const [currencySymbol, setCurrencySymbol] = useState("$");
  const [fiscalStartMonth, setFiscalStartMonth] = useState("1");
  const [goLiveDate, setGoLiveDate] = useState("");
  const [newUnit, setNewUnit] = useState("");
  const [unitError, setUnitError] = useState<string | null>(null);

  const canReadAccounting = hasPermission("accounting:read");
  const [deleteLocTarget, setDeleteLocTarget] = useState<Location | null>(null);
  const [deleteLocErr, setDeleteLocErr] = useState<string | null>(null);
  const [deleteLocCanDeactivate, setDeleteLocCanDeactivate] = useState(false);
  const [deleteCatTarget, setDeleteCatTarget] = useState<Category | null>(null);
  const [deleteCatErr, setDeleteCatErr] = useState<string | null>(null);
  const [deleteCatCanDeactivate, setDeleteCatCanDeactivate] = useState(false);

  const locationsQuery = useQuery({
    queryKey: ["locations", "all"],
    queryFn: () => apiRequest<Location[]>("/locations?include_inactive=true"),
  });

  const categoriesQuery = useQuery({
    queryKey: ["categories", "all"],
    queryFn: () => apiRequest<Category[]>("/categories?include_inactive=true"),
  });

  const usersQuery = useQuery({
    queryKey: ["users"],
    queryFn: () => apiRequest<User[]>("/users"),
    enabled: canManageUsers,
  });

  // Role picker: GET /roles is allowed for users:manage as well as roles:manage.
  const rolesQuery = useQuery({
    queryKey: ["roles"],
    queryFn: () => apiRequest<Role[]>("/roles"),
    enabled: canManageUsers,
  });
  const activeRoles = (rolesQuery.data ?? []).filter((r) => r.is_active);
  const defaultRoleId = activeRoles.find((r) => r.code === "cashier")?.id ?? activeRoles[0]?.id ?? "";
  const selectedNewRoleId = newRoleId || defaultRoleId;

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: async () => {
      const s = await apiRequest<SystemSetting>("/settings");
      setCompanyName(s.company_name);
      setCmPrefix(s.serial_prefix_custom_module);
      setFdPrefix(s.serial_prefix_finished_device);
      setCurrencyCode(s.currency_code || "USD");
      setCurrencySymbol(s.currency_symbol || "$");
      setFiscalStartMonth(String(s.fiscal_year_start_month || 1));
      setGoLiveDate(s.accounting_go_live_date || "");
      setIdleMinutes(String(s.idle_timeout_minutes));
      setSingleSession(s.single_active_session);
      return s;
    },
  });

  const inventoryAccountsQuery = useQuery({
    queryKey: ["accounts", "inventory-only"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts?account_type=asset"),
    enabled: canReadAccounting,
  });

  const auditQuery = useQuery({
    queryKey: ["audit-logs"],
    queryFn: () => apiRequest<AuditLog[]>("/settings/audit-logs?limit=50"),
    enabled: canReadAudit,
  });

  const createLocationMut = useMutation<Location, ApiError>({
    mutationFn: () =>
      apiRequest<Location>("/locations", {
        method: "POST",
        body: JSON.stringify({
          code: locCode.trim(),
          name: locName.trim(),
          location_type: locType,
        }),
      }),
    onSuccess: () => {
      setLocCode("");
      setLocName("");
      void refreshEntityLists(queryClient, "location");
    },
  });

  const toggleLocationMut = useMutation<
    Location,
    ApiError,
    { id: string; is_active?: boolean; inventory_account_id?: string | null }
  >({
    mutationFn: ({ id, ...body }) =>
      apiRequest<Location>(`/locations/${id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      setDeleteLocTarget(null);
      setDeleteLocErr(null);
      setDeleteLocCanDeactivate(false);
      void refreshEntityLists(queryClient, "location");
    },
    onError: (err) => setDeleteLocErr(err.message),
  });

  const deleteLocationMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/locations/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteLocTarget(null);
      setDeleteLocErr(null);
      setDeleteLocCanDeactivate(false);
      void refreshEntityLists(queryClient, "location");
    },
    onError: (err) => {
      setDeleteLocErr(err.message);
      if (err.status === 409) setDeleteLocCanDeactivate(true);
    },
  });

  const createCategoryMut = useMutation<Category, ApiError>({
    mutationFn: () =>
      apiRequest<Category>("/categories", {
        method: "POST",
        body: JSON.stringify({ name: catName.trim() }),
      }),
    onSuccess: () => {
      setCatName("");
      queryClient.invalidateQueries({ queryKey: ["categories"] });
    },
  });

  const toggleCategoryMut = useMutation<Category, ApiError, { id: string; is_active: boolean }>({
    mutationFn: ({ id, is_active }) =>
      apiRequest<Category>(`/categories/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_active }),
      }),
    onSuccess: () => {
      setDeleteCatTarget(null);
      setDeleteCatErr(null);
      setDeleteCatCanDeactivate(false);
      queryClient.invalidateQueries({ queryKey: ["categories"] });
    },
    onError: (err) => setDeleteCatErr(err.message),
  });

  const deleteCategoryMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/categories/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteCatTarget(null);
      setDeleteCatErr(null);
      setDeleteCatCanDeactivate(false);
      queryClient.invalidateQueries({ queryKey: ["categories"] });
    },
    onError: (err) => {
      setDeleteCatErr(err.message);
      if (err.status === 409) setDeleteCatCanDeactivate(true);
    },
  });

  const createUserMut = useMutation<User, ApiError>({
    mutationFn: () =>
      apiRequest<User>("/users", {
        method: "POST",
        body: JSON.stringify({
          username: newUsername.trim(),
          email: newEmail.trim(),
          full_name: newFullName.trim(),
          password: newPassword,
          role_id: selectedNewRoleId,
        }),
      }),
    onSuccess: () => {
      setNewUsername("");
      setNewEmail("");
      setNewFullName("");
      setNewPassword("");
      queryClient.invalidateQueries({ queryKey: ["users"] });
    },
  });

  const updateUserMut = useMutation<User, ApiError, { id: string; is_active?: boolean; role_id?: string }>({
    mutationFn: ({ id, ...body }) =>
      apiRequest<User>(`/users/${id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["users"] });
      queryClient.invalidateQueries({ queryKey: ["roles"] });
    },
  });

  const resetPasswordMut = useMutation<User, ApiError, { id: string; password: string }>({
    mutationFn: ({ id, password }) =>
      apiRequest<User>(`/users/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ password }),
      }),
    onSuccess: () => {
      setResetTarget(null);
      setResetPassword("");
    },
  });

  const canManageSecurity = canManageSettings && canManageUsers;
  const idleMinutesValue = Number(idleMinutes);
  const idleMinutesValid =
    Number.isInteger(idleMinutesValue) && idleMinutesValue >= 5 && idleMinutesValue <= 1440;

  const updateSecurityMut = useMutation<SystemSetting, ApiError>({
    mutationFn: () =>
      apiRequest<SystemSetting>("/settings", {
        method: "PATCH",
        body: JSON.stringify({
          idle_timeout_minutes: idleMinutesValue,
          single_active_session: singleSession,
        }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["settings"] });
      // The new inactivity limit applies to this tab right away.
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });

  const updateSettingsMut = useMutation<SystemSetting, ApiError>({
    mutationFn: () =>
      apiRequest<SystemSetting>("/settings", {
        method: "PATCH",
        body: JSON.stringify({
          company_name: companyName.trim(),
          serial_prefix_custom_module: cmPrefix.trim(),
          serial_prefix_finished_device: fdPrefix.trim(),
          currency_code: currencyCode.trim().toUpperCase(),
          currency_symbol: currencySymbol.trim() || "$",
          fiscal_year_start_month: Number(fiscalStartMonth) || 1,
          accounting_go_live_date: goLiveDate.trim() || null,
        }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
  });

  const addUnitMut = useMutation<SystemSetting, ApiError>({
    mutationFn: () =>
      apiRequest<SystemSetting>("/settings/units", {
        method: "POST",
        body: JSON.stringify({ unit: newUnit.trim() }),
      }),
    onSuccess: () => {
      setNewUnit("");
      setUnitError(null);
      queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (err) => setUnitError(err.message),
  });

  const removeUnitMut = useMutation<SystemSetting, ApiError, string>({
    mutationFn: (unit) =>
      apiRequest<SystemSetting>(`/settings/units/${encodeURIComponent(unit)}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      setUnitError(null);
      queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (err) => setUnitError(err.message),
  });

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Users &amp; Settings</h1>
      </div>

      <Tabs defaultValue="locations">
        <TabsList>
          <TabsTrigger value="locations">Locations</TabsTrigger>
          <TabsTrigger value="categories">Categories</TabsTrigger>
          {canManageUsers && <TabsTrigger value="users">Users &amp; Roles</TabsTrigger>}
          <TabsTrigger value="system">System Prefixes</TabsTrigger>
          {canReadAudit && <TabsTrigger value="audit">Audit Log</TabsTrigger>}
        </TabsList>

        <TabsContent value="locations" className="space-y-4">
          {canWriteLocations && (
            <Card>
              <CardHeader>
                <CardTitle>Add Storage Location</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {createLocationMut.isError && (
                  <Alert variant="destructive">{createLocationMut.error.message}</Alert>
                )}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
                  <Input
                    placeholder="Location code (e.g. LOC-A1)"
                    value={locCode}
                    onChange={(e) => setLocCode(e.target.value)}
                  />
                  <Input
                    placeholder="Location Name"
                    value={locName}
                    onChange={(e) => setLocName(e.target.value)}
                  />
                  <Select
                    value={locType}
                    onChange={(e) => setLocType(e.target.value as LocationType)}
                  >
                    <option value="warehouse">Warehouse</option>
                    <option value="rack">Rack</option>
                    <option value="shelf">Shelf</option>
                    <option value="box">Box</option>
                  </Select>
                  <Button
                    disabled={!locCode.trim() || !locName.trim() || createLocationMut.isPending}
                    onClick={() => createLocationMut.mutate()}
                  >
                    Add Location
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}

          <Card>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Code</TableHead>
                    <TableHead>Name</TableHead>
                    <TableHead>Type</TableHead>
                    <TableHead>GL Inventory Account</TableHead>
                    <TableHead>Status</TableHead>
                    {canWriteLocations && <TableHead className="text-right">Actions</TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(locationsQuery.data ?? []).map((loc) => (
                    <TableRow key={loc.id}>
                      <TableCell className="font-mono font-medium">{loc.code}</TableCell>
                      <TableCell>{loc.name}</TableCell>
                      <TableCell className="capitalize">{loc.location_type}</TableCell>
                      <TableCell className="min-w-[180px]">
                        <Select
                          className="h-8 text-xs"
                          disabled={!canWriteLocations}
                          value={loc.inventory_account_id ?? ""}
                          onChange={(e) =>
                            toggleLocationMut.mutate({
                              id: loc.id,
                              inventory_account_id: e.target.value || null,
                            })
                          }
                        >
                          <option value="">Default (1200 Inventory Asset)</option>
                          {(inventoryAccountsQuery.data ?? [])
                            .filter((a) => a.account_subtype === "inventory")
                            .map((a) => (
                              <option key={a.id} value={a.id}>
                                {a.code} — {a.name}
                              </option>
                            ))}
                        </Select>
                      </TableCell>
                      <TableCell>
                        <Badge variant={loc.is_active ? "success" : "secondary"}>
                          {loc.is_active ? "Active" : "Inactive"}
                        </Badge>
                      </TableCell>
                      {canWriteLocations && (
                        <TableCell className="text-right">
                          {loc.code !== "MAIN" && (
                            <div className="inline-flex items-center gap-1">
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() =>
                                  toggleLocationMut.mutate({
                                    id: loc.id,
                                    is_active: !loc.is_active,
                                  })
                                }
                              >
                                {loc.is_active ? "Deactivate" : "Activate"}
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive hover:text-destructive"
                                onClick={() => {
                                  setDeleteLocErr(null);
                                  setDeleteLocCanDeactivate(false);
                                  setDeleteLocTarget(loc);
                                }}
                                title="Delete unused location"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
                            </div>
                          )}
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="categories" className="space-y-4">
          {canWriteCategories && (
            <Card>
              <CardHeader>
                <CardTitle>Add Category</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {createCategoryMut.isError && (
                  <Alert variant="destructive">{createCategoryMut.error.message}</Alert>
                )}
                <div className="flex max-w-md gap-2">
                  <Input
                    placeholder="Enter category name"
                    value={catName}
                    onChange={(e) => setCatName(e.target.value)}
                  />
                  <Button
                    disabled={!catName.trim() || createCategoryMut.isPending}
                    onClick={() => createCategoryMut.mutate()}
                  >
                    Add
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}

          <Card>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Name</TableHead>
                    <TableHead>Slug</TableHead>
                    <TableHead>Status</TableHead>
                    {canWriteCategories && <TableHead className="text-right">Actions</TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(categoriesQuery.data ?? []).map((cat) => (
                    <TableRow key={cat.id}>
                      <TableCell className="font-medium">{cat.name}</TableCell>
                      <TableCell className="font-mono text-xs">{cat.slug}</TableCell>
                      <TableCell>
                        <Badge variant={cat.is_active ? "success" : "secondary"}>
                          {cat.is_active ? "Active" : "Inactive"}
                        </Badge>
                      </TableCell>
                      {canWriteCategories && (
                        <TableCell className="text-right">
                          <div className="inline-flex items-center gap-1">
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() =>
                                toggleCategoryMut.mutate({
                                  id: cat.id,
                                  is_active: !cat.is_active,
                                })
                              }
                            >
                              {cat.is_active ? "Deactivate" : "Activate"}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              className="text-destructive hover:text-destructive"
                              onClick={() => {
                                setDeleteCatErr(null);
                                setDeleteCatCanDeactivate(false);
                                setDeleteCatTarget(cat);
                              }}
                              title="Delete unused category"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </div>
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        {canManageUsers && (
          <TabsContent value="users" className="space-y-4">
            <Card>
              <CardHeader>
                <CardTitle>Create Internal User</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {createUserMut.isError && (
                  <Alert variant="destructive">{createUserMut.error.message}</Alert>
                )}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-5">
                  <Input
                    placeholder="Username"
                    value={newUsername}
                    onChange={(e) => setNewUsername(e.target.value)}
                  />
                  <Input
                    placeholder="Email"
                    value={newEmail}
                    onChange={(e) => setNewEmail(e.target.value)}
                  />
                  <Input
                    placeholder="Full Name"
                    value={newFullName}
                    onChange={(e) => setNewFullName(e.target.value)}
                  />
                  <Input
                    type="password"
                    placeholder="Password (min 8)"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                  />
                  <div className="flex gap-2">
                    <Select
                      aria-label="Role"
                      value={selectedNewRoleId}
                      onChange={(e) => setNewRoleId(e.target.value)}
                    >
                      {activeRoles.map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.name}
                        </option>
                      ))}
                    </Select>
                    <Button
                      disabled={
                        !selectedNewRoleId ||
                        !newUsername.trim() ||
                        !newEmail.trim() ||
                        newPassword.length < 8 ||
                        createUserMut.isPending
                      }
                      onClick={() => createUserMut.mutate()}
                    >
                      Add
                    </Button>
                  </div>
                </div>
                <p className="text-xs text-muted-foreground">
                  The user must choose their own password when they first sign in.
                </p>
              </CardContent>
            </Card>

            {updateUserMut.isError && (
              <Alert variant="destructive">{updateUserMut.error.message}</Alert>
            )}
            <Card>
              <CardContent className="p-0">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Username</TableHead>
                      <TableHead>Full Name</TableHead>
                      <TableHead>Email</TableHead>
                      <TableHead>Role</TableHead>
                      <TableHead>Status</TableHead>
                      <TableHead className="text-right">Action</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(usersQuery.data ?? []).map((u) => (
                      <TableRow key={u.id}>
                        <TableCell className="font-mono text-xs">{u.username}</TableCell>
                        <TableCell>{u.full_name}</TableCell>
                        <TableCell className="text-muted-foreground">{u.email}</TableCell>
                        <TableCell>
                          <Select
                            aria-label={`Role of ${u.username}`}
                            value={u.role.id}
                            onChange={(e) =>
                              updateUserMut.mutate({ id: u.id, role_id: e.target.value })
                            }
                          >
                            {/* Keep the current role selectable even if it is now inactive. */}
                            {!activeRoles.some((r) => r.id === u.role.id) && (
                              <option value={u.role.id}>{u.role.name}</option>
                            )}
                            {activeRoles.map((r) => (
                              <option key={r.id} value={r.id}>
                                {r.name}
                              </option>
                            ))}
                          </Select>
                        </TableCell>
                        <TableCell>
                          <Badge variant={u.is_active ? "success" : "secondary"}>
                            {u.is_active ? "Active" : "Disabled"}
                          </Badge>
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex items-center gap-1">
                            {u.id === currentUser?.id ? (
                              <Button variant="outline" size="sm" asChild>
                                <Link to={CHANGE_PASSWORD_PATH}>Change password</Link>
                              </Button>
                            ) : (
                              <Button
                                variant="outline"
                                size="sm"
                                onClick={() => {
                                  resetPasswordMut.reset();
                                  setResetPassword("");
                                  setResetTarget(u);
                                }}
                              >
                                Reset password
                              </Button>
                            )}
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() =>
                                updateUserMut.mutate({ id: u.id, is_active: !u.is_active })
                              }
                            >
                              {u.is_active ? "Disable" : "Enable"}
                            </Button>
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
          </TabsContent>
        )}

        <TabsContent value="system" className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle>Company &amp; Serial Prefixes</CardTitle>
              <CardDescription>
                Default units: {settingsQuery.data?.allowed_units.join(", ") ?? "pcs"}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {updateSettingsMut.isError && (
                <Alert variant="destructive">{updateSettingsMut.error.message}</Alert>
              )}
              {updateSettingsMut.isSuccess && (
                <Alert variant="success">System settings saved.</Alert>
              )}
              <div className="grid max-w-2xl grid-cols-1 gap-4 sm:grid-cols-3">
                <div className="space-y-1.5">
                  <Label htmlFor="company_name">Company Name</Label>
                  <Input
                    id="company_name"
                    disabled={!canManageSettings}
                    value={companyName}
                    onChange={(e) => setCompanyName(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="cm_prefix">Custom Module Prefix</Label>
                  <Input
                    id="cm_prefix"
                    disabled={!canManageSettings}
                    value={cmPrefix}
                    onChange={(e) => setCmPrefix(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="fd_prefix">Finished Machine Prefix</Label>
                  <Input
                    id="fd_prefix"
                    disabled={!canManageSettings}
                    value={fdPrefix}
                    onChange={(e) => setFdPrefix(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="currency_code">Currency Code</Label>
                  <Input
                    id="currency_code"
                    placeholder="USD / BDT / EUR"
                    disabled={!canManageSettings}
                    value={currencyCode}
                    onChange={(e) => setCurrencyCode(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="currency_symbol">Currency Symbol</Label>
                  <Input
                    id="currency_symbol"
                    placeholder="$ / ৳ / €"
                    disabled={!canManageSettings}
                    value={currencySymbol}
                    onChange={(e) => setCurrencySymbol(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="fiscal_start_month">Fiscal Year Start Month</Label>
                  <Select
                    id="fiscal_start_month"
                    disabled={!canManageSettings}
                    value={fiscalStartMonth}
                    onChange={(e) => setFiscalStartMonth(e.target.value)}
                  >
                    <option value="1">January (Calendar Year)</option>
                    <option value="4">April</option>
                    <option value="7">July</option>
                    <option value="10">October</option>
                  </Select>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="go_live_date">Accounting Go-Live Date</Label>
                  <Input
                    id="go_live_date"
                    type="date"
                    disabled={!canManageSettings}
                    value={goLiveDate}
                    onChange={(e) => setGoLiveDate(e.target.value)}
                  />
                </div>
              </div>
              {canManageSettings && (
                <Button
                  disabled={updateSettingsMut.isPending}
                  onClick={() => updateSettingsMut.mutate()}
                >
                  Save Settings
                </Button>
              )}

              <div className="space-y-3 border-t pt-4">
                <div>
                  <h3 className="text-sm font-medium">Units of Measure</h3>
                </div>
                {unitError && <Alert variant="destructive">{unitError}</Alert>}
                <div className="flex flex-wrap gap-2">
                  {(settingsQuery.data?.allowed_units ?? []).map((u) => (
                    <Badge key={u} variant="outline" className="gap-1.5 font-mono text-xs">
                      {u}
                      {canManageSettings && u !== "pcs" && (
                        <button
                          type="button"
                          className="text-muted-foreground hover:text-destructive"
                          onClick={() => removeUnitMut.mutate(u)}
                          disabled={removeUnitMut.isPending}
                          title={`Remove unit ${u}`}
                        >
                          ×
                        </button>
                      )}
                    </Badge>
                  ))}
                </div>
                {canManageSettings && (
                  <div className="flex max-w-sm gap-2">
                    <Input
                      placeholder="Add unit (e.g. box, pack, pair)"
                      value={newUnit}
                      onChange={(e) => setNewUnit(e.target.value)}
                    />
                    <Button
                      type="button"
                      variant="outline"
                      disabled={!newUnit.trim() || addUnitMut.isPending}
                      onClick={() => addUnitMut.mutate()}
                    >
                      Add Unit
                    </Button>
                  </div>
                )}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Sign-in Security</CardTitle>
              {!canManageSecurity && (
                <CardDescription>
                  Changing these needs both the settings and the user management permission.
                </CardDescription>
              )}
            </CardHeader>
            <CardContent className="space-y-4">
              {updateSecurityMut.isError && (
                <Alert variant="destructive">{updateSecurityMut.error.message}</Alert>
              )}
              {updateSecurityMut.isSuccess && (
                <Alert variant="success">Sign-in security saved.</Alert>
              )}
              <div className="max-w-xs space-y-1.5">
                <Label htmlFor="idle_timeout_minutes">
                  Sign out after inactivity (minutes)
                </Label>
                <Input
                  id="idle_timeout_minutes"
                  type="number"
                  min={5}
                  max={1440}
                  step={1}
                  disabled={!canManageSecurity}
                  value={idleMinutes}
                  onChange={(e) => setIdleMinutes(e.target.value)}
                />
                <p
                  className={
                    idleMinutesValid ? "text-xs text-muted-foreground" : "text-xs text-destructive"
                  }
                >
                  From 5 to 1440 minutes (24 hours).
                </p>
              </div>
              <div className="space-y-1 text-sm">
                <label className="flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    disabled={!canManageSecurity}
                    checked={singleSession}
                    onChange={(e) => setSingleSession(e.target.checked)}
                  />
                  Allow only one signed-in device per user
                </label>
                <p className="text-xs text-muted-foreground">
                  Signing in on a new device signs the user out everywhere else, from their next
                  sign-in. To do this for some roles only, use the Roles page.
                </p>
              </div>
              {canManageSecurity && (
                <Button
                  disabled={!idleMinutesValid || updateSecurityMut.isPending}
                  onClick={() => updateSecurityMut.mutate()}
                >
                  Save Security Settings
                </Button>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        {canReadAudit && (
          <TabsContent value="audit">
            <Card>
              <CardContent className="p-0">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Timestamp</TableHead>
                      <TableHead>Actor</TableHead>
                      <TableHead>Action</TableHead>
                      <TableHead>Entity</TableHead>
                      <TableHead>Details</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(auditQuery.data ?? []).map((log) => (
                      <TableRow key={log.id}>
                        <TableCell className="text-xs text-muted-foreground">
                          {new Date(log.created_at).toLocaleString()}
                        </TableCell>
                        <TableCell className="text-xs">{log.actor_username ?? "system"}</TableCell>
                        <TableCell>
                          <Badge variant="outline">{log.action}</Badge>
                        </TableCell>
                        <TableCell className="font-mono text-xs">{log.entity_type}</TableCell>
                        <TableCell className="max-w-[300px] truncate font-mono text-xs">
                          {JSON.stringify(log.details)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
          </TabsContent>
        )}
      </Tabs>

      <Dialog open={resetTarget !== null} onOpenChange={(open) => !open && setResetTarget(null)}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>Reset password: {resetTarget?.username}</DialogTitle>
            <DialogDescription>
              The user is signed out everywhere and must choose their own password at the next
              sign-in.
            </DialogDescription>
          </DialogHeader>
          {resetPasswordMut.isError && (
            <Alert variant="destructive">{resetPasswordMut.error.message}</Alert>
          )}
          <div className="space-y-1.5">
            <Label htmlFor="reset_password">Temporary password (min 8)</Label>
            <Input
              id="reset_password"
              type="password"
              autoComplete="new-password"
              value={resetPassword}
              onChange={(e) => setResetPassword(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setResetTarget(null)}>
              Cancel
            </Button>
            <Button
              disabled={resetPassword.length < 8 || resetPasswordMut.isPending}
              onClick={() =>
                resetTarget &&
                resetPasswordMut.mutate({ id: resetTarget.id, password: resetPassword })
              }
            >
              {resetPasswordMut.isPending ? "Saving..." : "Reset password"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={Boolean(deleteLocTarget)}
        onOpenChange={(o) => !o && setDeleteLocTarget(null)}
        title={`Delete Location — ${deleteLocTarget?.code ?? ""}`}
        description={`Delete location "${deleteLocTarget?.name ?? ""}" permanently? Locations with stock history must be deactivated instead.`}
        error={deleteLocErr}
        isDeleting={deleteLocationMut.isPending}
        onConfirm={() => deleteLocTarget && deleteLocationMut.mutate(deleteLocTarget.id)}
        fallbackAction={
          deleteLocCanDeactivate && deleteLocTarget
            ? {
                label: "Deactivate Instead",
                isPending: toggleLocationMut.isPending,
                onClick: () =>
                  toggleLocationMut.mutate({ id: deleteLocTarget.id, is_active: false }),
              }
            : undefined
        }
      />

      <ConfirmDeleteDialog
        open={Boolean(deleteCatTarget)}
        onOpenChange={(o) => !o && setDeleteCatTarget(null)}
        title={`Delete Category — ${deleteCatTarget?.name ?? ""}`}
        description="Delete this category permanently? Categories referenced by items must be deactivated instead."
        error={deleteCatErr}
        isDeleting={deleteCategoryMut.isPending}
        onConfirm={() => deleteCatTarget && deleteCategoryMut.mutate(deleteCatTarget.id)}
        fallbackAction={
          deleteCatCanDeactivate && deleteCatTarget
            ? {
                label: "Deactivate Instead",
                isPending: toggleCategoryMut.isPending,
                onClick: () =>
                  toggleCategoryMut.mutate({ id: deleteCatTarget.id, is_active: false }),
              }
            : undefined
        }
      />
    </div>
  );
}
