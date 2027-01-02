import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRightCircle, FileText, Pencil, Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { BranchBadge } from "@/components/common/BranchBadge";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import { LocationQuickAddSelect, PartyQuickAddSelect } from "@/components/common/QuickAddEntity";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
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
import {
  SalesLineEditor,
  hasMissingPrice,
  newSalesLine,
  salesLineBody,
  savedSalesLine,
  withListPrices,
  type SalesDraftLine,
} from "@/features/sales/SalesLineEditor";
import { SaleError } from "@/features/sales/SaleError";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { businessToday, minPriceOverride, useListPrices } from "@/lib/prices";
import type {
  CustomerSummary,
  ItemWithStock,
  Location,
  PaginatedResponse,
  QuotationOut,
  SalesInvoiceDetail,
} from "@/types/api";

function quoteBadgeVariant(
  s: string
): "default" | "secondary" | "success" | "warning" | "destructive" | "outline" {
  switch (s) {
    case "converted":
      return "success";
    case "accepted":
      return "default";
    case "sent":
      return "warning";
    case "cancelled":
    case "expired":
      return "destructive";
    default:
      return "secondary";
  }
}

export function QuotationsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canWrite = hasPermission("sales:write");
  const canPost = hasPermission("sales:post");

  const [statusFilter, setStatusFilter] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [scanBusy, setScanBusy] = useState(false);
  const [editing, setEditing] = useState<QuotationOut | null>(null);
  const [convertTarget, setConvertTarget] = useState<QuotationOut | null>(null);
  const [postOnConvert, setPostOnConvert] = useState(false);

  const [customerId, setCustomerId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [quoteDate, setQuoteDate] = useState(() => businessToday());
  const [validUntil, setValidUntil] = useState("");
  const [terms, setTerms] = useState("");
  const [notes, setNotes] = useState("");
  const [lines, setLines] = useState<SalesDraftLine[]>([]);

  const prices = useListPrices(
    lines.map((l) => l.item_id),
    { customerId, onDate: quoteDate, enabled: formOpen }
  );
  const pricedLines = withListPrices(lines, prices);

  const quotesQuery = useQuery({
    queryKey: ["sales", "quotations", statusFilter],
    queryFn: () =>
      apiRequest<QuotationOut[]>(
        `/sales/quotations${statusFilter ? `?status_filter=${encodeURIComponent(statusFilter)}` : ""}`
      ),
  });

  const customersQuery = useQuery({
    queryKey: ["sales", "customers"],
    queryFn: () => apiRequest<CustomerSummary[]>("/sales/customers"),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });

  const itemsQuery = useQuery({
    queryKey: ["items", "for-sales"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
  });

  const allItems = itemsQuery.data?.items ?? [];

  const openCreate = (presetCustomerId = "") => {
    saveMut.reset();
    setEditing(null);
    setCustomerId(presetCustomerId);
    setLocationId(locationsQuery.data?.[0]?.id ?? "");
    setQuoteDate(businessToday());
    setValidUntil("");
    setTerms("");
    setNotes("");
    setLines([newSalesLine(`q-${Date.now()}`, undefined)]);
    setFormOpen(true);
  };

  useEffect(() => {
    const qpCust = searchParams.get("customerId");
    if (qpCust) {
      openCreate(qpCust);
      setSearchParams({}, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  const openEdit = (q: QuotationOut) => {
    saveMut.reset();
    setEditing(q);
    setCustomerId(q.customer_id);
    setLocationId(q.location_id ?? locationsQuery.data?.[0]?.id ?? "");
    setQuoteDate(q.quote_date);
    setValidUntil(q.valid_until ?? "");
    setTerms(q.terms ?? "");
    setNotes(q.notes ?? "");
    setLines(q.lines.map(savedSalesLine));
    setFormOpen(true);
  };

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["sales"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["items"] });
  };

  const saveMut = useMutation<QuotationOut, ApiError, string | undefined>({
    mutationFn: (reason) => {
      const payload = {
        customer_id: customerId,
        location_id: locationId || null,
        quote_date: quoteDate || null,
        valid_until: validUntil || null,
        terms: terms.trim() || null,
        notes: notes.trim() || null,
        lines: pricedLines.map(salesLineBody),
        ...minPriceOverride(reason),
      };
      if (editing) {
        return apiRequest<QuotationOut>(`/sales/quotations/${editing.id}`, {
          method: "PATCH",
          body: JSON.stringify(payload),
        });
      }
      return apiRequest<QuotationOut>("/sales/quotations", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
    onSuccess: () => {
      setFormOpen(false);
      invalidateAll();
    },
  });

  const statusMut = useMutation<QuotationOut, ApiError, { id: string; status: string }>({
    mutationFn: ({ id, status }) =>
      apiRequest<QuotationOut>(`/sales/quotations/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: invalidateAll,
  });

  const deleteMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/sales/quotations/${id}`, { method: "DELETE" }),
    onSuccess: invalidateAll,
  });

  const convertMut = useMutation<SalesInvoiceDetail, ApiError, string | undefined>({
    mutationFn: (reason) =>
      apiRequest<SalesInvoiceDetail>(`/sales/quotations/${convertTarget?.id}/convert-to-invoice`, {
        method: "POST",
        body: JSON.stringify({ post_immediately: postOnConvert, ...minPriceOverride(reason) }),
      }),
    onSuccess: (inv) => {
      setConvertTarget(null);
      invalidateAll();
      navigate(`/invoices?highlight=${inv.id}`);
    },
  });

  const quotes = quotesQuery.data ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <FileText className="h-5 w-5" />
            Quotations / Estimates
          </h1>
        </div>
        {canWrite && (
          <Button onClick={() => openCreate()}>
            <Plus className="h-4 w-4" />
            New Quotation
          </Button>
        )}
      </div>

      <div className="flex items-center gap-2">
        <Select
          className="w-48"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="">All Statuses</option>
          <option value="draft">Draft</option>
          <option value="sent">Sent</option>
          <option value="accepted">Accepted</option>
          <option value="converted">Converted</option>
          <option value="cancelled">Cancelled</option>
        </Select>
      </div>

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Quote #</TableHead>
                <TableHead>Customer</TableHead>
                <TableHead>Dates</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Discounts (-)</TableHead>
                <TableHead className="text-right">Net Total</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {quotes.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                    No quotations created yet.
                  </TableCell>
                </TableRow>
              ) : (
                quotes.map((q) => (
                  <TableRow key={q.id}>
                    <TableCell className="font-mono text-xs font-semibold">
                      {q.quotation_number}
                      <BranchBadge code={q.branch_code} />
                    </TableCell>
                    <TableCell className="font-medium">{q.customer_name}</TableCell>
                    <TableCell className="font-mono text-xs">
                      <div>{q.quote_date}</div>
                      {q.valid_until && (
                        <div className="text-muted-foreground">Valid: {q.valid_until}</div>
                      )}
                    </TableCell>
                    <TableCell>
                      <Badge variant={quoteBadgeVariant(q.status)} className="capitalize">
                        {q.status}
                      </Badge>
                      {q.status !== "converted" && q.lines.some((l) => l.below_min_price) && (
                        <div className="mt-1 text-xs text-destructive">Below minimum price</div>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs text-amber-700">
                      -{formatCurrency(q.discount_total, symbol)}
                    </TableCell>
                    <TableCell className="text-right font-mono font-semibold">
                      {formatCurrency(q.total, symbol)}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="inline-flex items-center gap-1">
                        {canWrite && q.status === "draft" && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => statusMut.mutate({ id: q.id, status: "sent" })}
                          >
                            Send
                          </Button>
                        )}
                        {canWrite && q.status === "sent" && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => statusMut.mutate({ id: q.id, status: "accepted" })}
                          >
                            Accept
                          </Button>
                        )}
                        {canWrite &&
                          q.status !== "converted" &&
                          q.status !== "cancelled" &&
                          q.status !== "expired" && (
                            <>
                              <Button
                                size="sm"
                                onClick={() => {
                                  convertMut.reset();
                                  setConvertTarget(q);
                                  setPostOnConvert(canPost);
                                }}
                              >
                                <ArrowRightCircle className="h-3.5 w-3.5" />
                                Convert to Invoice
                              </Button>
                              <Button size="sm" variant="ghost" onClick={() => openEdit(q)}>
                                <Pencil className="h-3.5 w-3.5" />
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive"
                                onClick={() => deleteMut.mutate(q.id)}
                              >
                                <Trash2 className="h-3.5 w-3.5" />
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
        <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {editing ? `Edit Quotation — ${editing.quotation_number}` : "New Sales Quotation"}
            </DialogTitle>
            <DialogDescription>
              Build a quote with +/- item quantities and line discounts. Does not deduct stock.
            </DialogDescription>
          </DialogHeader>
          <SaleError
            error={saveMut.error}
            pending={saveMut.isPending || scanBusy}
            onApprove={saveMut.mutate}
          />
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
              <div className="space-y-1 sm:col-span-2">
                <Label>Customer *</Label>
                <PartyQuickAddSelect partyType="customer" value={customerId} onChange={(v) => setCustomerId(v)}>
                  <option value="">Select customer...</option>
                  {(customersQuery.data ?? []).map((c) => (
                    <option key={c.recipient.id} value={c.recipient.id}>
                      {c.recipient.name}
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Quote Date</Label>
                <Input
                  type="date"
                  value={quoteDate}
                  onChange={(e) => setQuoteDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Valid Until</Label>
                <Input
                  type="date"
                  value={validUntil}
                  onChange={(e) => setValidUntil(e.target.value)}
                />
              </div>
            </div>

            <SalesLineEditor
              lines={lines}
              prices={prices}
              items={allItems}
              onChange={setLines}
              onBusyChange={setScanBusy}
              saving={saveMut.isPending}
            />

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Fulfillment Warehouse</Label>
                <LocationQuickAddSelect value={locationId} onChange={(v) => setLocationId(v)}>
                  {(locationsQuery.data ?? []).map((loc) => (
                    <option key={loc.id} value={loc.id}>
                      {loc.code} — {loc.name}
                    </option>
                  ))}
                </LocationQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Terms &amp; Validity Note</Label>
                <Input value={terms} onChange={(e) => setTerms(e.target.value)} placeholder="Net 30" />
              </div>
            </div>
            <div className="space-y-1">
              <Label>Customer Memo / Notes</Label>
              <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                !customerId ||
                lines.some((l) => !l.item_id || (Number(l.quantity) || 0) <= 0) ||
                prices.pending ||
                hasMissingPrice(pricedLines) ||
                scanBusy ||
                saveMut.isPending
              }
              onClick={() => saveMut.mutate(undefined)}
            >
              {saveMut.isPending ? "Saving..." : "Save Quotation"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(convertTarget)} onOpenChange={(o) => !o && setConvertTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Convert {convertTarget?.quotation_number} to Invoice</DialogTitle>
            <DialogDescription>
              Copies customer, products, prices, and discounts into a Sales Invoice without
              retyping. Each quotation can only be converted once.
            </DialogDescription>
          </DialogHeader>
          <SaleError
            error={convertMut.error}
            pending={convertMut.isPending}
            onApprove={convertMut.mutate}
          />
          {canPost && (
            <label className="flex cursor-pointer items-center gap-2 rounded-md border p-3 text-xs font-medium">
              <input
                type="checkbox"
                checked={postOnConvert}
                onChange={(e) => setPostOnConvert(e.target.checked)}
              />
              Post Invoice to General Ledger &amp; deduct stock immediately (Admin)
            </label>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setConvertTarget(null)}>
              Cancel
            </Button>
            <Button disabled={convertMut.isPending} onClick={() => convertMut.mutate(undefined)}>
              {convertMut.isPending ? "Converting..." : "Create Sales Invoice"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
