import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FilePlus2, FileText, Pencil, Plus, Search, Users } from "lucide-react";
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
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { usePriceTiers } from "@/lib/prices";
import type { CustomerSummary, Recipient } from "@/types/api";

export function CustomersPage() {
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canWrite = hasPermission("sales:write");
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
  const [creditLimit, setCreditLimit] = useState("");
  const [tierId, setTierId] = useState("");
  const [notes, setNotes] = useState("");
  const [addressLine, setAddressLine] = useState("");
  const [city, setCity] = useState("");
  const [country, setCountry] = useState("");

  const customersQuery = useQuery({
    queryKey: ["sales", "customers", search, includeArchived],
    queryFn: () => {
      const p = new URLSearchParams();
      if (search.trim()) p.set("search", search.trim());
      if (includeArchived) p.set("include_archived", "true");
      const qs = p.toString();
      return apiRequest<CustomerSummary[]>(`/sales/customers${qs ? `?${qs}` : ""}`);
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
    setCreditLimit("");
    setTierId("");
    setNotes("");
    setAddressLine("");
    setCity("");
    setCountry("");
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
    setCreditLimit(rec.credit_limit ?? "");
    setTierId(rec.price_tier_id ?? "");
    setNotes(rec.notes ?? "");
    setFormOpen(true);
  };

  const tiersQuery = usePriceTiers();
  const tiers = tiersQuery.data ?? [];

  const saveMut = useMutation<Recipient, ApiError>({
    mutationFn: () => {
      const base = {
        recipient_type: "customer",
        name: name.trim(),
        company_name: companyName.trim() || null,
        contact_person: contactPerson.trim() || null,
        phone: phone.trim() || null,
        email: email.trim() || null,
        tax_number: taxNumber.trim() || null,
        payment_terms_days: Number(paymentTermsDays) || 30,
        credit_limit: creditLimit.trim() ? creditLimit.trim() : null,
        notes: notes.trim() || null,
        // Sent only when changed: it needs prices:manage.
        ...(tierId !== (editing?.price_tier_id ?? "") ? { price_tier_id: tierId || null } : {}),
      };
      if (editing) {
        return apiRequest<Recipient>(`/recipients/${editing.id}`, {
          method: "PATCH",
          body: JSON.stringify(base),
        });
      }
      return apiRequest<Recipient>("/recipients", {
        method: "POST",
        body: JSON.stringify({
          ...base,
          initial_address:
            addressLine.trim() && city.trim() && country.trim()
              ? {
                  label: "Primary",
                  address_line: addressLine.trim(),
                  city: city.trim(),
                  country: country.trim(),
                  is_default: true,
                }
              : null,
        }),
      });
    },
    onSuccess: () => {
      setFormOpen(false);
      queryClient.invalidateQueries({ queryKey: ["sales"] });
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
      queryClient.invalidateQueries({ queryKey: ["sales"] });
      void refreshEntityLists(queryClient, "recipient");
    },
  });

  const rows = customersQuery.data ?? [];
  const totalOpenAr = rows.reduce((s, r) => s + Number(r.open_ar_balance), 0);
  const totalInvoiced = rows.reduce((s, r) => s + Number(r.total_invoiced), 0);
  const totalCollected = rows.reduce((s, r) => s + Number(r.total_collected), 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Users className="h-5 w-5" />
            Customers &amp; Receivables Directory
          </h1>
        </div>
        {canWrite && (
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" />
            New Customer
          </Button>
        )}
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Active Customers</CardDescription>
            <CardTitle className="text-lg font-mono">{rows.length}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Open AR Balance</CardDescription>
            <CardTitle className="text-lg font-mono text-amber-700">
              {formatCurrency(totalOpenAr, symbol)}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Total Invoiced</CardDescription>
            <CardTitle className="text-lg font-mono">
              {formatCurrency(totalInvoiced, symbol)}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Total Collected</CardDescription>
            <CardTitle className="text-lg font-mono text-emerald-700">
              {formatCurrency(totalCollected, symbol)}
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
              placeholder="Search customer name, company, email..."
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
            Show archived customers
          </label>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Customer / Company</TableHead>
                <TableHead>Contact</TableHead>
                <TableHead className="text-right">Terms / Limit</TableHead>
                <TableHead className="text-right">Open Invoices</TableHead>
                <TableHead className="text-right">Open AR</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={6} className="py-8 text-center text-muted-foreground">
                    No customers found.
                  </TableCell>
                </TableRow>
              ) : (
                rows.map((row) => (
                  <TableRow key={row.recipient.id}>
                    <TableCell>
                      <div className="flex items-center gap-2 font-medium">
                        <span>{row.recipient.name}</span>
                        {row.recipient.is_archived && <Badge variant="outline">Archived</Badge>}
                      </div>
                      {row.recipient.company_name && (
                        <div className="text-xs text-muted-foreground">
                          {row.recipient.company_name}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-xs">
                      <div>{row.recipient.contact_person ?? row.recipient.email ?? "—"}</div>
                      {row.recipient.phone && (
                        <div className="text-muted-foreground">{row.recipient.phone}</div>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      <div>Net {row.recipient.payment_terms_days}d</div>
                      {row.recipient.credit_limit && (
                        <div className="text-muted-foreground">
                          Limit: {formatCurrency(row.recipient.credit_limit, symbol)}
                        </div>
                      )}
                      {row.recipient.price_tier_id && (
                        <div className="text-xs text-muted-foreground">
                          Prices:{" "}
                          {tiers.find((t) => t.id === row.recipient.price_tier_id)?.name ?? "other"}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono">{row.open_invoice_count}</TableCell>
                    <TableCell className="text-right font-mono font-semibold">
                      {formatCurrency(row.open_ar_balance, symbol)}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="inline-flex items-center gap-1">
                        {canWrite && (
                          <>
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => navigate(`/quotations?customerId=${row.recipient.id}`)}
                            >
                              <FileText className="h-3.5 w-3.5" />
                              Quote
                            </Button>
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => navigate(`/invoices?customerId=${row.recipient.id}`)}
                            >
                              <FilePlus2 className="h-3.5 w-3.5" />
                              Invoice
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              title="Edit customer"
                              aria-label={`Edit ${row.recipient.name}`}
                              onClick={() => openEdit(row.recipient)}
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </Button>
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
                          </>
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
            <DialogTitle>{editing ? `Edit Customer — ${editing.name}` : "New Customer"}</DialogTitle>
            <DialogDescription>
              Customer terms and credit limit automatically apply to Quotations and Sales Invoices.
            </DialogDescription>
          </DialogHeader>
          {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1 sm:col-span-2">
              <Label>Customer Display Name *</Label>
              <Input value={name} onChange={(e) => setName(e.target.value)} />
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
              <Label>Payment Terms (days)</Label>
              <Input
                type="number"
                min="0"
                value={paymentTermsDays}
                onChange={(e) => setPaymentTermsDays(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Credit Limit ({symbol}, optional)</Label>
              <Input
                type="number"
                min="0"
                step="any"
                placeholder="No limit"
                value={creditLimit}
                onChange={(e) => setCreditLimit(e.target.value)}
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="customer-tier">Price group</Label>
              <Select
                id="customer-tier"
                value={tierId}
                disabled={!hasPermission("prices:manage")}
                onChange={(e) => setTierId(e.target.value)}
              >
                <option value="">Retail (default)</option>
                {tiers
                  .filter((t) => t.code !== "retail")
                  .map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                {tierId && !tiers.some((t) => t.id === tierId && t.code !== "retail") && (
                  <option value={tierId}>
                    {tiers.some((t) => t.id === tierId) ? "Retail" : "Current group"}
                  </option>
                )}
              </Select>
              {!hasPermission("prices:manage") && (
                <p className="text-xs text-muted-foreground">Only head office can change this.</p>
              )}
            </div>
            {!editing && (
              <>
                <div className="space-y-1 sm:col-span-2">
                  <Label>Billing / Shipping Address (optional)</Label>
                  <Input
                    value={addressLine}
                    placeholder="Street address..."
                    onChange={(e) => setAddressLine(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label>City</Label>
                  <Input value={city} onChange={(e) => setCity(e.target.value)} />
                </div>
                <div className="space-y-1">
                  <Label>Country</Label>
                  <Input value={country} onChange={(e) => setCountry(e.target.value)} />
                </div>
              </>
            )}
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
              {saveMut.isPending ? "Saving..." : "Save Customer"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
