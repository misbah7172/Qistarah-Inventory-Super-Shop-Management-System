import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Download, FileBarChart, Printer, XCircle } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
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
import { useAuth } from "@/features/auth/useAuth";
import { COSTS_PERMISSION } from "@/lib/costs";
import { apiRequest, apiRequestWithScope } from "@/lib/api";
import { branchScopeLabel } from "@/lib/branch";
import { downloadCsvFile } from "@/lib/csvExport";
import { useCurrency } from "@/lib/currency";
import { printElementInIframe } from "@/lib/printHtml";
import type {
  Account,
  AccountLedgerOut,
  AgingReportOut,
  BalanceSheetOut,
  ProfitAndLossOut,
  PurchasesByVendorRow,
  SalesByCustomerRow,
  SalesByItemRow,
  StatementSection,
  TrialBalanceOut,
} from "@/types/api";

type ReportKey =
  | "pl"
  | "bs"
  | "tb"
  | "ledger"
  | "ar"
  | "ap"
  | "by-customer"
  | "by-item"
  | "by-vendor";

const REPORTS: { key: ReportKey; label: string; permission: string }[] = [
  { key: "pl", label: "Profit & Loss", permission: "accounting:read" },
  { key: "bs", label: "Balance Sheet", permission: "accounting:read" },
  { key: "tb", label: "Trial Balance", permission: "accounting:read" },
  { key: "ledger", label: "Account Ledger", permission: "accounting:read" },
  { key: "ar", label: "AR Aging", permission: "sales:read" },
  { key: "ap", label: "AP Aging", permission: "payables:read" },
  { key: "by-customer", label: "Sales by Customer", permission: "sales:read" },
  { key: "by-item", label: "Sales by Item", permission: "sales:read" },
  { key: "by-vendor", label: "Purchases by Vendor", permission: "payables:read" },
];

const todayIso = () => new Date().toISOString().slice(0, 10);
const yearStartIso = () => `${new Date().getFullYear()}-01-01`;

/** A report query; `branchScope` is the `X-Branch-Scope` header (branch codes or `all`). */
function useReport<T>(enabled: boolean, path: string) {
  const query = useQuery({
    queryKey: ["financial-reports", path],
    queryFn: () => apiRequestWithScope<T>(path),
    enabled,
  });
  return { ...query, data: query.data?.data, branchScope: query.data?.branchScope ?? null };
}

function BalancedBadge({ ok, label }: { ok: boolean; label: string }) {
  return (
    <Badge variant={ok ? "success" : "destructive"} className="gap-1">
      {ok ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
      {label}
    </Badge>
  );
}

export function FinancialReportsPage() {
  const { hasPermission } = useAuth();
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const { symbol } = useCurrency();
  const money = (v: string | null | undefined) => formatCurrency(v ?? "0", symbol);
  const available = REPORTS.filter((r) => hasPermission(r.permission));
  const [tab, setTab] = useState<ReportKey>(available[0]?.key ?? "pl");
  const [start, setStart] = useState(yearStartIso);
  const [end, setEnd] = useState(todayIso);
  const [asOf, setAsOf] = useState(todayIso);
  const [accountId, setAccountId] = useState("");
  const printRef = useRef<HTMLDivElement>(null);

  const range = `start_date=${start}&end_date=${end}`;
  const pl = useReport<ProfitAndLossOut>(tab === "pl", `/reports/profit-and-loss?${range}`);
  const bs = useReport<BalanceSheetOut>(tab === "bs", `/reports/balance-sheet?as_of=${asOf}`);
  const tb = useReport<TrialBalanceOut>(tab === "tb", `/reports/trial-balance?as_of=${asOf}`);
  const ledger = useReport<AccountLedgerOut>(
    tab === "ledger" && !!accountId,
    `/reports/account-ledger?account_id=${accountId}&${range}`
  );
  const ar = useReport<AgingReportOut>(tab === "ar", `/reports/ar-aging?as_of=${asOf}`);
  const ap = useReport<AgingReportOut>(tab === "ap", `/reports/ap-aging?as_of=${asOf}`);
  const byCustomer = useReport<SalesByCustomerRow[]>(
    tab === "by-customer",
    `/reports/sales-by-customer?${range}`
  );
  const byItem = useReport<SalesByItemRow[]>(tab === "by-item", `/reports/sales-by-item?${range}`);
  const byVendor = useReport<PurchasesByVendorRow[]>(
    tab === "by-vendor",
    `/reports/purchases-by-vendor?${range}`
  );
  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: tab === "ledger",
  });

  const usesRange = ["pl", "ledger", "by-customer", "by-item", "by-vendor"].includes(tab);
  const current = {
    pl, bs, tb, ledger, ar, ap, "by-customer": byCustomer, "by-item": byItem, "by-vendor": byVendor,
  }[tab];
  const title = REPORTS.find((r) => r.key === tab)?.label ?? "Report";
  const period = usesRange ? `${start} to ${end}` : `as of ${asOf}`;

  const statementCsv = (sections: StatementSection[], extra: [string, string][]) => [
    ...sections.flatMap((s) => [
      ...s.lines.map((l) => ({ section: s.title, code: l.code ?? "", account: l.name, amount: l.amount })),
      { section: s.title, code: "", account: `Total ${s.title}`, amount: s.total },
    ]),
    ...extra.map(([account, amount]) => ({ section: "", code: "", account, amount })),
  ];

  const exportCsv = () => {
    const file = `${tab}_${usesRange ? `${start}_${end}` : asOf}.csv`;
    if (tab === "pl" && pl.data) {
      downloadCsvFile(file, ["section", "code", "account", "amount"], statementCsv(pl.data.sections, [
        ["Gross Profit", pl.data.gross_profit],
        ["Net Income", pl.data.net_income],
      ]));
    } else if (tab === "bs" && bs.data) {
      downloadCsvFile(file, ["section", "code", "account", "amount"], statementCsv(bs.data.sections, [
        ["Total Liabilities & Equity", bs.data.total_liabilities_and_equity],
      ]));
    } else if (tab === "tb" && tb.data) {
      downloadCsvFile(file, ["code", "name", "account_type", "debit", "credit"], [
        ...tb.data.lines,
        { code: "", name: "Total", account_type: "", debit: tb.data.total_debit, credit: tb.data.total_credit },
      ]);
    } else if (tab === "ledger" && ledger.data) {
      downloadCsvFile(
        file,
        ["entry_date", "entry_number", "source_type", "source_reference", "memo", "description", "debit", "credit", "balance"],
        ledger.data.lines
      );
    } else if ((tab === "ar" || tab === "ap") && (tab === "ar" ? ar : ap).data) {
      const d = (tab === "ar" ? ar : ap).data!;
      downloadCsvFile(
        file,
        ["party_name", "current", "days_1_30", "days_31_60", "days_61_90", "days_over_90", "unapplied_credits", "total"],
        [...d.rows, d.totals] as unknown as Record<string, unknown>[]
      );
    } else if (tab === "by-customer" && byCustomer.data) {
      downloadCsvFile(
        file,
        [
          "customer_name", "invoice_count", "gross_sales", "returns", "net_sales",
          ...(canSeeCosts ? ["cogs", "gross_profit", "margin_percent"] : []),
        ],
        byCustomer.data as unknown as Record<string, unknown>[]
      );
    } else if (tab === "by-item" && byItem.data) {
      downloadCsvFile(
        file,
        [
          "sku", "item_name", "quantity_sold", "quantity_returned", "net_quantity", "gross_sales",
          "returns", "net_sales",
          ...(canSeeCosts ? ["cogs", "gross_profit", "margin_percent"] : []),
        ],
        byItem.data as unknown as Record<string, unknown>[]
      );
    } else if (tab === "by-vendor" && byVendor.data) {
      downloadCsvFile(
        file,
        ["vendor_name", "bill_count", "bills_total", "expense_count", "expenses_total", "returns_total", "net_purchases", "paid_in_period", "open_balance"],
        byVendor.data as unknown as Record<string, unknown>[]
      );
    }
  };

  const num = "text-right tabular-nums";

  const Statement = ({ sections, footer }: { sections: StatementSection[]; footer: ReactNode }) => (
    <Table>
      <TableBody>
        {sections.map((s) => (
          <SectionRows key={s.key} section={s} />
        ))}
        {footer}
      </TableBody>
    </Table>
  );

  function SectionRows({ section }: { section: StatementSection }) {
    return (
      <>
        <TableRow className="bg-muted/40">
          <TableCell colSpan={2} className="font-semibold">
            {section.title}
          </TableCell>
        </TableRow>
        {section.lines.length === 0 && (
          <TableRow>
            <TableCell className="pl-8 text-muted-foreground">No activity</TableCell>
            <TableCell className={num}>{money("0")}</TableCell>
          </TableRow>
        )}
        {section.lines.map((l) => (
          <TableRow key={`${section.key}-${l.account_id ?? l.name}`}>
            <TableCell className="pl-8">
              {l.code ? <span className="mr-2 font-mono text-xs text-muted-foreground">{l.code}</span> : null}
              {l.name}
            </TableCell>
            <TableCell className={num}>{money(l.amount)}</TableCell>
          </TableRow>
        ))}
        <TableRow>
          <TableCell className="font-medium">Total {section.title}</TableCell>
          <TableCell className={`${num} font-medium`}>{money(section.total)}</TableCell>
        </TableRow>
      </>
    );
  }

  const TotalRow = ({ label, value, strong }: { label: string; value: string; strong?: boolean }) => (
    <TableRow className={strong ? "border-t-2" : undefined}>
      <TableCell className={strong ? "text-base font-bold" : "font-semibold"}>{label}</TableCell>
      <TableCell className={`${num} ${strong ? "text-base font-bold" : "font-semibold"}`}>
        {money(value)}
      </TableCell>
    </TableRow>
  );

  const Aging = ({ data }: { data: AgingReportOut }) => (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
        <BalancedBadge
          ok={data.ties_to_gl}
          label={`Ties to ${data.kind === "receivables" ? "AR" : "AP"} control: ${money(data.control_account_balance)}`}
        />
        <span className="text-muted-foreground">
          Current open balances, aged by days past due as of {data.as_of}.
        </span>
      </div>
      <Table sortable>
        <TableHeader>
          <TableRow>
            <TableHead>{data.kind === "receivables" ? "Customer" : "Vendor"}</TableHead>
            <TableHead className="text-right">Current</TableHead>
            <TableHead className="text-right">1–30</TableHead>
            <TableHead className="text-right">31–60</TableHead>
            <TableHead className="text-right">61–90</TableHead>
            <TableHead className="text-right">&gt; 90</TableHead>
            <TableHead className="text-right">Unapplied credits</TableHead>
            <TableHead className="text-right">Total</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {data.rows.length === 0 && (
            <TableRow>
              <TableCell colSpan={canSeeCosts ? 8 : 5} className="text-center text-muted-foreground">
                Nothing outstanding.
              </TableCell>
            </TableRow>
          )}
          {[...data.rows, data.totals].map((r, i) => (
            <TableRow data-fixed={i === data.rows.length ? "" : undefined}
              key={r.party_id + i}
              className={i === data.rows.length ? "border-t-2 font-semibold" : undefined}
              title={r.documents.map((d) => `${d.document_number}: ${d.balance}`).join("\n")}
            >
              <TableCell>{r.party_name}</TableCell>
              <TableCell className={num}>{money(r.current)}</TableCell>
              <TableCell className={num}>{money(r.days_1_30)}</TableCell>
              <TableCell className={num}>{money(r.days_31_60)}</TableCell>
              <TableCell className={num}>{money(r.days_61_90)}</TableCell>
              <TableCell className={num}>{money(r.days_over_90)}</TableCell>
              <TableCell data-sort={r.unapplied_credits} className={num}>
                {Number(r.unapplied_credits) ? `(${money(r.unapplied_credits)})` : money("0")}
              </TableCell>
              <TableCell className={`${num} font-medium`}>{money(r.total)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </>
  );

  const pct = (v: string | null) => (v === null ? "—" : `${v}%`);

  if (available.length === 0) {
    return <Alert variant="destructive">You do not have access to financial reports.</Alert>;
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold">
            <FileBarChart className="h-6 w-6" /> Financial Reports
          </h1>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" onClick={exportCsv} disabled={!current.data}>
            <Download className="mr-2 h-4 w-4" /> CSV
          </Button>
          <Button
            variant="outline"
            disabled={!current.data}
            onClick={() => printElementInIframe(printRef.current, { title, pageSizeCss: "A4" })}
          >
            <Printer className="mr-2 h-4 w-4" /> Print
          </Button>
        </div>
      </div>

      <Tabs value={tab} onValueChange={(v) => setTab(v as ReportKey)}>
        <TabsList className="flex h-auto flex-wrap justify-start">
          {available.map((r) => (
            <TabsTrigger key={r.key} value={r.key}>
              {r.label}
            </TabsTrigger>
          ))}
        </TabsList>

        <Card className="mt-4">
          <CardContent className="flex flex-wrap items-end gap-4 pt-6">
            {usesRange ? (
              <>
                <div className="space-y-1">
                  <Label>From</Label>
                  <Input type="date" value={start} onChange={(e) => setStart(e.target.value)} />
                </div>
                <div className="space-y-1">
                  <Label>To</Label>
                  <Input type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
                </div>
              </>
            ) : (
              <div className="space-y-1">
                <Label>As of</Label>
                <Input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} />
              </div>
            )}
            {tab === "ledger" && (
              <div className="min-w-72 space-y-1">
                <Label>Account</Label>
                <Select value={accountId} onChange={(e) => setAccountId(e.target.value)}>
                  <option value="">Select an account…</option>
                  {(accountsQuery.data ?? []).map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.code} - {a.name}
                    </option>
                  ))}
                </Select>
              </div>
            )}
          </CardContent>
        </Card>

        {current.isError && (
          <Alert variant="destructive" className="mt-4">
            {(current.error as Error).message}
          </Alert>
        )}

        <div ref={printRef} className="mt-4">
          <div className="mb-2">
            <h2 className="text-lg font-semibold">{title}</h2>
            <p className="text-xs text-muted-foreground">
              {period}
              {current.branchScope && <> · Branches: {branchScopeLabel(current.branchScope)}</>}
            </p>
          </div>
          <Card>
            <CardContent className="p-0 sm:p-2">
              <TabsContent value="pl" className="mt-0">
                {pl.data && (
                  <Statement
                    sections={pl.data.sections.slice(0, 1)}
                    footer={
                      <>
                        <SectionRows section={pl.data.sections[1]} />
                        <TotalRow label="Gross Profit" value={pl.data.gross_profit} />
                        <SectionRows section={pl.data.sections[2]} />
                        <TotalRow label="Operating Profit" value={pl.data.operating_profit} />
                        <SectionRows section={pl.data.sections[3]} />
                        <TotalRow label="Net Income" value={pl.data.net_income} strong />
                      </>
                    }
                  />
                )}
              </TabsContent>

              <TabsContent value="bs" className="mt-0">
                <p className="px-3 pt-3 text-xs text-muted-foreground">
                  The balance sheet is consolidated (all branches). With several branches,
                  select &quot;All branches&quot; in the header to view it; the P&amp;L, trial
                  balance, ledger, aging and sales / purchases reports work per branch.
                </p>
                {bs.data && (
                  <>
                    <div className="p-3">
                      <BalancedBadge
                        ok={bs.data.is_balanced}
                        label={bs.data.is_balanced ? "Assets = Liabilities + Equity" : "Out of balance"}
                      />
                    </div>
                    <Statement
                      sections={bs.data.sections}
                      footer={
                        <TotalRow
                          label="Total Liabilities & Equity"
                          value={bs.data.total_liabilities_and_equity}
                          strong
                        />
                      }
                    />
                  </>
                )}
              </TabsContent>

              <TabsContent value="tb" className="mt-0">
                {tb.data && (
                  <Table sortable>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Code</TableHead>
                        <TableHead>Account</TableHead>
                        <TableHead>Type</TableHead>
                        <TableHead className="text-right">Debit</TableHead>
                        <TableHead className="text-right">Credit</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {tb.data.lines.map((l) => (
                        <TableRow key={l.account_id}>
                          <TableCell className="font-mono text-xs">{l.code}</TableCell>
                          <TableCell>{l.name}</TableCell>
                          <TableCell className="capitalize">{l.account_type}</TableCell>
                          <TableCell className={num}>{Number(l.debit) ? money(l.debit) : ""}</TableCell>
                          <TableCell className={num}>{Number(l.credit) ? money(l.credit) : ""}</TableCell>
                        </TableRow>
                      ))}
                      <TableRow data-fixed="" className="border-t-2 font-semibold">
                        <TableCell colSpan={3}>
                          Total{" "}
                          <BalancedBadge ok={tb.data.is_balanced} label={tb.data.is_balanced ? "Balanced" : "Out of balance"} />
                        </TableCell>
                        <TableCell className={num}>{money(tb.data.total_debit)}</TableCell>
                        <TableCell className={num}>{money(tb.data.total_credit)}</TableCell>
                      </TableRow>
                    </TableBody>
                  </Table>
                )}
              </TabsContent>

              <TabsContent value="ledger" className="mt-0">
                {!accountId && (
                  <p className="p-6 text-center text-sm text-muted-foreground">Choose an account.</p>
                )}
                {ledger.data && (
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Date</TableHead>
                        <TableHead>Entry</TableHead>
                        <TableHead>Source</TableHead>
                        <TableHead>Memo</TableHead>
                        <TableHead className="text-right">Debit</TableHead>
                        <TableHead className="text-right">Credit</TableHead>
                        <TableHead className="text-right">Balance</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      <TableRow className="bg-muted/40">
                        <TableCell colSpan={6} className="font-medium">
                          Opening balance — {ledger.data.code} {ledger.data.name}
                        </TableCell>
                        <TableCell className={num}>{money(ledger.data.opening_balance)}</TableCell>
                      </TableRow>
                      {ledger.data.lines.map((l, i) => (
                        <TableRow key={`${l.journal_entry_id}-${i}`}>
                          <TableCell>{l.entry_date}</TableCell>
                          <TableCell className="font-mono text-xs">{l.entry_number}</TableCell>
                          <TableCell className="text-xs">
                            {l.source_type.replace(/_/g, " ")}
                            {l.source_reference ? ` · ${l.source_reference}` : ""}
                          </TableCell>
                          <TableCell className="max-w-xs truncate" title={l.description ?? l.memo}>
                            {l.description || l.memo}
                          </TableCell>
                          <TableCell className={num}>{Number(l.debit) ? money(l.debit) : ""}</TableCell>
                          <TableCell className={num}>{Number(l.credit) ? money(l.credit) : ""}</TableCell>
                          <TableCell className={num}>{money(l.balance)}</TableCell>
                        </TableRow>
                      ))}
                      <TableRow className="border-t-2 font-semibold">
                        <TableCell colSpan={4}>Closing balance</TableCell>
                        <TableCell className={num}>{money(ledger.data.total_debit)}</TableCell>
                        <TableCell className={num}>{money(ledger.data.total_credit)}</TableCell>
                        <TableCell className={num}>{money(ledger.data.closing_balance)}</TableCell>
                      </TableRow>
                    </TableBody>
                  </Table>
                )}
              </TabsContent>

              <TabsContent value="ar" className="mt-0 p-2">
                {ar.data && <Aging data={ar.data} />}
              </TabsContent>
              <TabsContent value="ap" className="mt-0 p-2">
                {ap.data && <Aging data={ap.data} />}
              </TabsContent>

              <TabsContent value="by-customer" className="mt-0">
                {byCustomer.data && (
                  <Table sortable>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Customer</TableHead>
                        <TableHead className="text-right">Invoices</TableHead>
                        <TableHead className="text-right">Sales</TableHead>
                        <TableHead className="text-right">Returns</TableHead>
                        <TableHead className="text-right">Net sales</TableHead>
                        {canSeeCosts && (
                          <TableHead className="text-right">COGS</TableHead>
                        )}
                        {canSeeCosts && (
                          <TableHead className="text-right">Gross profit</TableHead>
                        )}
                        {canSeeCosts && (
                          <TableHead className="text-right">Margin</TableHead>
                        )}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {byCustomer.data.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={canSeeCosts ? 8 : 5} className="text-center text-muted-foreground">
                            No sales in this period.
                          </TableCell>
                        </TableRow>
                      )}
                      {byCustomer.data.map((r) => (
                        <TableRow key={r.customer_id}>
                          <TableCell>{r.customer_name}</TableCell>
                          <TableCell className={num}>{r.invoice_count}</TableCell>
                          <TableCell className={num}>{money(r.gross_sales)}</TableCell>
                          <TableCell className={num}>{money(r.returns)}</TableCell>
                          <TableCell className={`${num} font-medium`}>{money(r.net_sales)}</TableCell>
                          {canSeeCosts && (
                            <TableCell className={num}>{money(r.cogs)}</TableCell>
                          )}
                          {canSeeCosts && (
                            <TableCell className={num}>{money(r.gross_profit)}</TableCell>
                          )}
                          {canSeeCosts && (
                            <TableCell className={num}>{pct(r.margin_percent)}</TableCell>
                          )}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </TabsContent>

              <TabsContent value="by-item" className="mt-0">
                {byItem.data && (
                  <Table sortable>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Item</TableHead>
                        <TableHead className="text-right">Qty sold</TableHead>
                        <TableHead className="text-right">Qty returned</TableHead>
                        <TableHead className="text-right">Net sales</TableHead>
                        {canSeeCosts && (
                          <TableHead className="text-right">COGS</TableHead>
                        )}
                        {canSeeCosts && (
                          <TableHead className="text-right">Gross profit</TableHead>
                        )}
                        {canSeeCosts && (
                          <TableHead className="text-right">Margin</TableHead>
                        )}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {byItem.data.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={canSeeCosts ? 7 : 4} className="text-center text-muted-foreground">
                            No sales in this period.
                          </TableCell>
                        </TableRow>
                      )}
                      {byItem.data.map((r) => (
                        <TableRow key={r.item_id}>
                          <TableCell>
                            <div className="font-medium">{r.item_name}</div>
                            <div className="font-mono text-xs text-muted-foreground">{r.sku}</div>
                          </TableCell>
                          <TableCell className={num}>{Number(r.quantity_sold)}</TableCell>
                          <TableCell className={num}>{Number(r.quantity_returned)}</TableCell>
                          <TableCell className={`${num} font-medium`}>{money(r.net_sales)}</TableCell>
                          {canSeeCosts && (
                            <TableCell className={num}>{money(r.cogs)}</TableCell>
                          )}
                          {canSeeCosts && (
                            <TableCell className={num}>{money(r.gross_profit)}</TableCell>
                          )}
                          {canSeeCosts && (
                            <TableCell className={num}>{pct(r.margin_percent)}</TableCell>
                          )}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </TabsContent>

              <TabsContent value="by-vendor" className="mt-0">
                {byVendor.data && (
                  <Table sortable>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Vendor</TableHead>
                        <TableHead className="text-right">Bills</TableHead>
                        <TableHead className="text-right">Expenses</TableHead>
                        <TableHead className="text-right">Returns</TableHead>
                        <TableHead className="text-right">Net purchases</TableHead>
                        <TableHead className="text-right">Paid in period</TableHead>
                        <TableHead className="text-right">Open balance</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {byVendor.data.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={canSeeCosts ? 7 : 4} className="text-center text-muted-foreground">
                            No purchases in this period.
                          </TableCell>
                        </TableRow>
                      )}
                      {byVendor.data.map((r) => (
                        <TableRow key={r.vendor_id}>
                          <TableCell>{r.vendor_name}</TableCell>
                          <TableCell data-sort={r.bills_total} className={num}>
                            {money(r.bills_total)}{" "}
                            <span className="text-xs text-muted-foreground">({r.bill_count})</span>
                          </TableCell>
                          <TableCell data-sort={r.expenses_total} className={num}>
                            {money(r.expenses_total)}{" "}
                            <span className="text-xs text-muted-foreground">({r.expense_count})</span>
                          </TableCell>
                          <TableCell className={num}>{money(r.returns_total)}</TableCell>
                          <TableCell className={`${num} font-medium`}>{money(r.net_purchases)}</TableCell>
                          <TableCell className={num}>{money(r.paid_in_period)}</TableCell>
                          <TableCell className={num}>{money(r.open_balance)}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </TabsContent>

              {current.isLoading && (
                <p className="p-6 text-center text-sm text-muted-foreground">Loading…</p>
              )}
            </CardContent>
          </Card>
        </div>
      </Tabs>
    </div>
  );
}
