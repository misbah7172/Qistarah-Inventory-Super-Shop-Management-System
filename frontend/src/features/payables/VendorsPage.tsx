import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, FilePlus2, Pencil, Plus, Search } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { formatCurrency } from "@/components/common/StockStatusBadge";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type { Recipient, VendorSummary } from "@/types/api";

export function VendorsPage() {
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const currency = useCurrency();
  const { symbol } = currency;
  const queryClient = useQueryClient();

  const canWrite = hasPermission("payables:write");
  const [search, setSearch] = useState("");
  const [includeArchived, setIncludeArchived] = useState(false);

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Recipient | null>(null);
  const [name, setName] = useState("");
  const [companyName, setCompanyName] = useState("");
  const [contactPerson, setContactPerson] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [taxNumber, setTaxNumber] = useState("");
  const [paymentTermsDays, setPaymentTermsDays] = useState("30");
  const [defaultCurrency, setDefaultCurrency] = useState("");
  const [notes, setNotes] = useState("");

  const vendorsQuery = useQuery({
    queryKey: ["payables", "vendors", search, includeArchived],
    queryFn: () => {
      const p = new URLSearchParams();
      if (search.trim()) p.set("search", search.trim());
      if (includeArchived) p.set("include_archived", "true");
      const qs = p.toString();
      return apiRequest<VendorSummary[]>(`/payables/vendors${qs ? `?${qs}` : ""}`);
    },
  });

  const openCreate = () => {
    setEditing(null);
    setName("");
    setCompanyName("");
    setContactPerson("");
    setPhone("");
    setEmail("");
    setTaxNumber("");
    setPaymentTermsDays("30");
    setDefaultCurrency(currency.code);
    setNotes("");
    setFormOpen(true);
  };

  const openEdit = (rec: Recipient) => {
    setEditing(rec);
    setName(rec.name);
    setCompanyName(rec.company_name ?? "");
    setContactPerson(rec.contact_person ?? "");
    setPhone(rec.phone ?? "");
    setEmail(rec.email ?? "");
    setTaxNumber(rec.tax_number ?? "");
    setPaymentTermsDays(String(rec.payment_terms_days ?? 30));
    setDefaultCurrency(rec.default_currency);
    setNotes(rec.notes ?? "");
    setFormOpen(true);
  };

  const saveMut = useMutation<Recipient, ApiError>({
    mutationFn: () => {
      const body = {
        recipient_type: "vendor",
        name: name.trim(),
        company_name: companyName.trim() || null,
        contact_person: contactPerson.trim() || null,
        phone: phone.trim() || null,
        email: email.trim() || null,
        tax_number: taxNumber.trim() || null,
        payment_terms_days: Number(paymentTermsDays) || 30,
        default_currency: defaultCurrency.trim().toUpperCase() || currency.code,
        notes: notes.trim() || null,
      };
      if (editing) {
        return apiRequest<Recipient>(`/recipients/${editing.id}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        });
      }
      return apiRequest<Recipient>("/recipients", {
        method: "POST",
        body: JSON.stringify(body),
      });
    },
    onSuccess: () => {
      setFormOpen(false);
      queryClient.invalidateQueries({ queryKey: ["payables"] });
      void refreshEntityLists(queryClient, "recipient");
    },
  });

  const archiveMut = useMutation<Recipient, ApiError, { id: string; archived: boolean }>({
    mutationFn: ({ id, archived }) =>
      apiRequest<Recipient>(`/recipients/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_archived: archived }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["payables"] });
      void refreshEntityLists(queryClient, "recipient");
    },
  });

  const rows = vendorsQuery.data ?? [];
  const totalOpenAp = rows.reduce((s, r) => s + Number(r.open_ap_balance), 0);
  const totalBilled = rows.reduce((s, r) => s + Number(r.total_billed), 0);
  const totalPaid = rows.reduce((s, r) => s + Number(r.total_paid), 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Building2 className="h-5 w-5" />
            Vendors &amp; Payables Directory
          </h1>
        </div>
        {canWrite && (
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" />
            New Vendor
          </Button>
        )}
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Active Vendors</CardDescription>
            <CardTitle className="text-lg font-mono">{rows.length}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Open AP Balance</CardDescription>
            <CardTitle className="text-lg font-mono text-amber-700">
              {formatCurrency(totalOpenAp, symbol)}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Total Billed</CardDescription>
            <CardTitle className="text-lg font-mono">
              {formatCurrency(totalBilled, symbol)}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Total Paid</CardDescription>
            <CardTitle className="text-lg font-mono text-emerald-700">
              {formatCurrency(totalPaid, symbol)}
            </CardTitle>
          </CardHeader>
        </Card>
      </div>

      <Card>
        <CardContent className="flex flex-wrap items-center justify-between gap-3 pt-4">
          <div className="relative w-full max-w-sm">
            <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              className="pl-9"
              placeholder="Search vendor name, company, email..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <label className="flex cursor-pointer items-center gap-2 text-xs">
            <input
              type="checkbox"
              checked={includeArchived}
              onChange={(e) => setIncludeArchived(e.target.checked)}
            />
            Show archived vendors
          </label>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Vendor / Company</TableHead>
                <TableHead>Contact / Tax ID</TableHead>
                <TableHead className="text-right">Terms</TableHead>
                <TableHead className="text-right">Open Bills</TableHead>
                <TableHead className="text-right">Open AP</TableHead>
                <TableHead className="text-right">Advances</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                    No vendors registered yet.
                  </TableCell>
                </TableRow>
              ) : (
                rows.map((row) => (
                  <TableRow key={row.recipient.id}>
                    <TableCell>
                      <div className="flex items-center gap-2 font-medium">
                        <span>{row.recipient.name}</span>
                        {row.recipient.is_archived && (
                          <Badge variant="outline">Archived</Badge>
                        )}
                      </div>
                      {row.recipient.company_name && (
                        <div className="text-xs text-muted-foreground">
                          {row.recipient.company_name}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-xs">
                      <div>{row.recipient.contact_person ?? row.recipient.email ?? "—"}</div>
                      {row.recipient.tax_number && (
                        <div className="font-mono text-muted-foreground">
                          Tax: {row.recipient.tax_number}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      Net {row.recipient.payment_terms_days}d
                    </TableCell>
                    <TableCell className="text-right font-mono">{row.open_bill_count}</TableCell>
                    <TableCell className="text-right font-mono font-semibold">
                      {formatCurrency(row.open_ap_balance, symbol)}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      {Number(row.open_advance_balance) > 0
                        ? formatCurrency(row.open_advance_balance, symbol)
                        : "—"}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="inline-flex items-center gap-1">
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => navigate(`/bills?vendorId=${row.recipient.id}`)}
                          >
                            <FilePlus2 className="h-3.5 w-3.5" />
                            Bill
                          </Button>
                        )}
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => openEdit(row.recipient)}
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                        )}
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() =>
                              archiveMut.mutate({
                                id: row.recipient.id,
                                archived: !row.recipient.is_archived,
                              })
                            }
                          >
                            {row.recipient.is_archived ? "Restore" : "Archive"}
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
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{editing ? `Edit Vendor — ${editing.name}` : "New Vendor"}</DialogTitle>
            <DialogDescription>
              Vendors are used on Purchase Orders, Vendor Bills, Expenses, and Purchase Returns.
            </DialogDescription>
          </DialogHeader>
          {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1 sm:col-span-2">
              <Label>Vendor Display Name *</Label>
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. Acme Microelectronics Ltd"
              />
            </div>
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
            <div className="space-y-1">
              <Label>Tax / VAT / EIN Number</Label>
              <Input value={taxNumber} onChange={(e) => setTaxNumber(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Payment Terms (days)</Label>
              <Input
                type="number"
                min="0"
                value={paymentTermsDays}
                onChange={(e) => setPaymentTermsDays(e.target.value)}
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label>Notes</Label>
              <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>
              Cancel
            </Button>
            <Button disabled={!name.trim() || saveMut.isPending} onClick={() => saveMut.mutate()}>
              {saveMut.isPending ? "Saving..." : "Save Vendor"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
