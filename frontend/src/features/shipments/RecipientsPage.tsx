import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MapPin, Plus, Search, Trash2, X } from "lucide-react";
import { useState } from "react";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";

import { refreshEntityLists } from "@/components/common/QuickAddEntity";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type { Recipient, RecipientType } from "@/types/api";

export function RecipientsPage() {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canCreate = hasPermission("shipments:prepare");
  const canDelete = hasPermission("recipients:write");

  const [search, setSearch] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [addrTarget, setAddrTarget] = useState<Recipient | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Recipient | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [canArchiveFallback, setCanArchiveFallback] = useState(false);

  const [recType, setRecType] = useState<RecipientType>("customer");
  const [name, setName] = useState("");
  const [companyName, setCompanyName] = useState("");
  const [contactPerson, setContactPerson] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");

  const [addrLabel, setAddrLabel] = useState("Primary");
  const [addressLine, setAddressLine] = useState("");
  const [city, setCity] = useState("");
  const [districtState, setDistrictState] = useState("");
  const [postalCode, setPostalCode] = useState("");
  const [country, setCountry] = useState("");

  const recipientsQuery = useQuery({
    queryKey: ["recipients", search],
    queryFn: () => {
      const q = search.trim() ? `?search=${encodeURIComponent(search.trim())}` : "";
      return apiRequest<Recipient[]>(`/recipients${q}`);
    },
  });

  const createMut = useMutation<Recipient, ApiError>({
    mutationFn: () =>
      apiRequest<Recipient>("/recipients", {
        method: "POST",
        body: JSON.stringify({
          recipient_type: recType,
          name: name.trim(),
          company_name: companyName.trim() || null,
          contact_person: contactPerson.trim() || null,
          phone: phone.trim() || null,
          email: email.trim() || null,
          initial_address:
            addressLine.trim() && city.trim() && country.trim()
              ? {
                  label: addrLabel.trim() || "Primary",
                  address_line: addressLine.trim(),
                  city: city.trim(),
                  district_state: districtState.trim() || null,
                  postal_code: postalCode.trim() || null,
                  country: country.trim(),
                  is_default: true,
                }
              : null,
        }),
      }),
    onSuccess: () => {
      setCreateOpen(false);
      setName("");
      setCompanyName("");
      setContactPerson("");
      setPhone("");
      setEmail("");
      setAddressLine("");
      setCity("");
      setDistrictState("");
      setPostalCode("");
      setCountry("");
      void refreshEntityLists(queryClient, "recipient");
    },
  });

  const addAddressMut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest(`/recipients/${addrTarget?.id}/addresses`, {
        method: "POST",
        body: JSON.stringify({
          label: addrLabel.trim() || "Branch",
          address_line: addressLine.trim(),
          city: city.trim(),
          district_state: districtState.trim() || null,
          postal_code: postalCode.trim() || null,
          country: country.trim(),
          is_default: false,
        }),
      }),
    onSuccess: () => {
      setAddrTarget(null);
      setAddressLine("");
      setCity("");
      setDistrictState("");
      setPostalCode("");
      setCountry("");
      void refreshEntityLists(queryClient, "recipient");
    },
  });

  const deleteRecMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/recipients/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteTarget(null);
      setDeleteError(null);
      setCanArchiveFallback(false);
      void refreshEntityLists(queryClient, "recipient");
    },
    onError: (err) => {
      setDeleteError(err.message);
      if (err.status === 409) {
        setCanArchiveFallback(true);
      }
    },
  });

  const archiveRecMut = useMutation<Recipient, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<Recipient>(`/recipients/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_archived: true }),
      }),
    onSuccess: () => {
      setDeleteTarget(null);
      setDeleteError(null);
      setCanArchiveFallback(false);
      void refreshEntityLists(queryClient, "recipient");
    },
    onError: (err) => setDeleteError(err.message),
  });

  const deleteAddrMut = useMutation<void, ApiError, { recipientId: string; addressId: string }>({
    mutationFn: ({ recipientId, addressId }) =>
      apiRequest(`/recipients/${recipientId}/addresses/${addressId}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      void refreshEntityLists(queryClient, "recipient");
    },
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Recipients &amp; Vendors</h1>
        </div>
        {canCreate && (
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="h-4 w-4" />
            New Recipient
          </Button>
        )}
      </div>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm font-medium">Search Directory</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="relative max-w-md">
            <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              className="pl-9"
              placeholder="Search name, company, contact, phone..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Name / Company</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Contact</TableHead>
                <TableHead>Saved Addresses</TableHead>
                {canCreate && <TableHead className="text-right">Action</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {(recipientsQuery.data ?? []).length === 0 ? (
                <TableRow>
                  <TableCell colSpan={5} className="py-8 text-center text-muted-foreground">
                    No recipients registered yet.
                  </TableCell>
                </TableRow>
              ) : (
                recipientsQuery.data?.map((rec) => (
                  <TableRow key={rec.id}>
                    <TableCell>
                      <div className="font-medium">{rec.name}</div>
                      {rec.company_name && (
                        <div className="text-xs text-muted-foreground">{rec.company_name}</div>
                      )}
                    </TableCell>
                    <TableCell>
                      <Badge variant="outline" className="capitalize">
                        {rec.recipient_type}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-xs">
                      <div>{rec.contact_person ?? "—"}</div>
                      <div className="text-muted-foreground">
                        {[rec.phone, rec.email].filter(Boolean).join(" • ")}
                      </div>
                    </TableCell>
                    <TableCell className="space-y-1 text-xs">
                      {rec.addresses.map((a) => (
                        <div key={a.id} className="flex items-center gap-1">
                          <Badge variant={a.is_default ? "default" : "secondary"} className="mr-1">
                            {a.label}
                          </Badge>
                          <span>
                            {a.address_line}, {a.city}, {a.country}
                          </span>
                          {canDelete && (
                            <button
                              type="button"
                              className="ml-1 rounded p-0.5 text-muted-foreground hover:text-destructive"
                              onClick={() =>
                                deleteAddrMut.mutate({ recipientId: rec.id, addressId: a.id })
                              }
                              title="Remove address"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                      ))}
                      {rec.addresses.length === 0 && (
                        <span className="text-muted-foreground">No saved addresses</span>
                      )}
                    </TableCell>
                    {(canCreate || canDelete) && (
                      <TableCell className="text-right">
                        <div className="inline-flex items-center gap-1">
                          {canCreate && (
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => {
                                setAddrTarget(rec);
                                setAddrLabel("Branch");
                                setAddressLine("");
                                setCity("");
                                setDistrictState("");
                                setPostalCode("");
                                setCountry("");
                              }}
                            >
                              <MapPin className="h-3.5 w-3.5" />
                              Add Address
                            </Button>
                          )}
                          {canDelete && (
                            <Button
                              variant="ghost"
                              size="sm"
                              className="text-destructive hover:text-destructive"
                              onClick={() => {
                                setDeleteError(null);
                                setCanArchiveFallback(false);
                                setDeleteTarget(rec);
                              }}
                              title="Delete or archive recipient"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          )}
                        </div>
                      </TableCell>
                    )}
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-h-[90vh] max-w-xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>New Recipient / Vendor</DialogTitle>
            <DialogDescription>
              Historical shipments snapshot recipient details at creation time.
            </DialogDescription>
          </DialogHeader>
          {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Type</Label>
                <Select
                  value={recType}
                  onChange={(e) => setRecType(e.target.value as RecipientType)}
                >
                  <option value="customer">Customer</option>
                  <option value="vendor">Vendor</option>
                  <option value="partner">Partner</option>
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Recipient Name</Label>
                <Input value={name} onChange={(e) => setName(e.target.value)} />
              </div>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Company Name</Label>
                <Input value={companyName} onChange={(e) => setCompanyName(e.target.value)} />
              </div>
              <div className="space-y-1">
                <Label>Contact Person</Label>
                <Input value={contactPerson} onChange={(e) => setContactPerson(e.target.value)} />
              </div>
              <div className="space-y-1">
                <Label>Phone</Label>
                <Input value={phone} onChange={(e) => setPhone(e.target.value)} />
              </div>
              <div className="space-y-1">
                <Label>Email</Label>
                <Input value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
            </div>

            <div className="border-t pt-3">
              <Label className="text-xs uppercase text-muted-foreground">Primary Address</Label>
              <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Input
                  placeholder="Address label (e.g. HQ)"
                  value={addrLabel}
                  onChange={(e) => setAddrLabel(e.target.value)}
                />
                <Input
                  placeholder="Full street address"
                  value={addressLine}
                  onChange={(e) => setAddressLine(e.target.value)}
                />
                <Input placeholder="City" value={city} onChange={(e) => setCity(e.target.value)} />
                <Input
                  placeholder="District / State"
                  value={districtState}
                  onChange={(e) => setDistrictState(e.target.value)}
                />
                <Input
                  placeholder="Postal Code"
                  value={postalCode}
                  onChange={(e) => setPostalCode(e.target.value)}
                />
                <Input
                  placeholder="Country"
                  value={country}
                  onChange={(e) => setCountry(e.target.value)}
                />
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!name.trim() || createMut.isPending}
              onClick={() => createMut.mutate()}
            >
              Create Recipient
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(addrTarget)} onOpenChange={(o) => !o && setAddrTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Add Address for {addrTarget?.name}</DialogTitle>
          </DialogHeader>
          {addAddressMut.isError && (
            <Alert variant="destructive">{addAddressMut.error.message}</Alert>
          )}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              placeholder="Label (e.g. Warehouse 2)"
              value={addrLabel}
              onChange={(e) => setAddrLabel(e.target.value)}
            />
            <Input
              placeholder="Street Address"
              value={addressLine}
              onChange={(e) => setAddressLine(e.target.value)}
            />
            <Input placeholder="City" value={city} onChange={(e) => setCity(e.target.value)} />
            <Input
              placeholder="District / State"
              value={districtState}
              onChange={(e) => setDistrictState(e.target.value)}
            />
            <Input
              placeholder="Postal Code"
              value={postalCode}
              onChange={(e) => setPostalCode(e.target.value)}
            />
            <Input
              placeholder="Country"
              value={country}
              onChange={(e) => setCountry(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAddrTarget(null)}>
              Cancel
            </Button>
            <Button
              disabled={!addressLine.trim() || !city.trim() || !country.trim() || addAddressMut.isPending}
              onClick={() => addAddressMut.mutate()}
            >
              Save Address
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(o) => {
          if (!o) {
            setDeleteTarget(null);
            setDeleteError(null);
            setCanArchiveFallback(false);
          }
        }}
        title={`Delete Recipient — ${deleteTarget?.name ?? ""}`}
        description="Delete this recipient and its saved addresses? Recipients linked to historical shipments can be archived instead."
        error={deleteError}
        isDeleting={deleteRecMut.isPending}
        onConfirm={() => deleteTarget && deleteRecMut.mutate(deleteTarget.id)}
        fallbackAction={
          canArchiveFallback && deleteTarget
            ? {
                label: "Archive Instead",
                isPending: archiveRecMut.isPending,
                onClick: () => archiveRecMut.mutate(deleteTarget.id),
              }
            : undefined
        }
      />
    </div>
  );
}
