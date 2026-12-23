import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, FileText, Folder, FolderOpen, FolderTree } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { formatBytes } from "@/components/common/Attachments";
import { Alert } from "@/components/ui/alert";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Attachment, AttachmentPartyType, FolderMonth, FolderParty } from "@/types/api";

interface Selection {
  period: string;
  partyType: AttachmentPartyType;
  partyName: string | null;
}

const PARTY_LABEL: Record<AttachmentPartyType, string> = { vendor: "Vendors", client: "Clients" };

function monthLabel(period: string): string {
  const [y, m] = period.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleString(undefined, { month: "long", year: "numeric" });
}

function documentLink(att: Attachment): string | null {
  if (att.entity_type === "vendor_bill") return `/bills?billId=${att.entity_id}`;
  if (att.entity_type === "expense") return `/expenses?expenseId=${att.entity_id}`;
  if (att.entity_type === "sales_invoice") return `/invoices?invoiceId=${att.entity_id}`;
  return null;
}

function PartyFolder({
  period,
  partyType,
  parties,
  selection,
  onSelect,
}: {
  period: string;
  partyType: AttachmentPartyType;
  parties: FolderParty[];
  selection: Selection | null;
  onSelect: (s: Selection) => void;
}) {
  const total = parties.reduce((n, p) => n + p.file_count, 0);
  const isSel = (name: string | null) =>
    selection?.period === period &&
    selection.partyType === partyType &&
    selection.partyName === name;
  return (
    <div>
      <button
        type="button"
        onClick={() => onSelect({ period, partyType, partyName: null })}
        className={cn(
          "flex w-full items-center gap-2 rounded px-2 py-1 text-left text-sm hover:bg-accent",
          isSel(null) && "bg-primary/10 text-primary"
        )}
      >
        {total > 0 ? <FolderOpen className="h-4 w-4" /> : <Folder className="h-4 w-4" />}
        <span className="flex-1">{PARTY_LABEL[partyType]}</span>
        <span className="text-xs text-muted-foreground">{total}</span>
      </button>
      <div className="ml-5 space-y-0.5">
        {parties.map((p) => (
          <button
            key={p.party_name}
            type="button"
            onClick={() => onSelect({ period, partyType, partyName: p.party_name })}
            className={cn(
              "flex w-full items-center gap-2 rounded px-2 py-0.5 text-left text-xs text-muted-foreground hover:bg-accent hover:text-foreground",
              isSel(p.party_name) && "bg-primary/10 text-primary"
            )}
          >
            <Folder className="h-3.5 w-3.5 shrink-0" />
            <span className="flex-1 truncate">{p.party_name}</span>
            <span>{p.file_count}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

export function DocumentsPage() {
  const [openMonths, setOpenMonths] = useState<Set<string>>(new Set());
  const [selection, setSelection] = useState<Selection | null>(null);

  const foldersQuery = useQuery({
    queryKey: ["attachments", "folders"],
    queryFn: () => apiRequest<FolderMonth[]>("/attachments/folders"),
  });

  const filesQuery = useQuery({
    queryKey: ["attachments", "browse", selection],
    enabled: Boolean(selection),
    queryFn: () => {
      const params = new URLSearchParams({
        period: selection!.period,
        party_type: selection!.partyType,
      });
      if (selection!.partyName) params.set("party_name", selection!.partyName);
      return apiRequest<Attachment[]>(`/attachments/browse?${params.toString()}`);
    },
  });

  const months = foldersQuery.data ?? [];
  // The newest month starts expanded.
  const isOpen = (period: string) =>
    openMonths.has(period) || (openMonths.size === 0 && period === months[0]?.period);
  const toggle = (period: string) =>
    setOpenMonths((prev) => {
      const next = new Set(prev.size === 0 && months[0] ? [months[0].period] : prev);
      if (next.has(period)) next.delete(period);
      else next.add(period);
      return next;
    });

  const files = filesQuery.data ?? [];

  return (
    <div className="space-y-6">
      <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
        <FolderTree className="h-5 w-5" />
        Documents
      </h1>

      {foldersQuery.isError && <Alert variant="destructive">{foldersQuery.error.message}</Alert>}

      <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm">Folders</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            {months.length === 0 && !foldersQuery.isLoading && (
              <div className="py-6 text-center text-sm text-muted-foreground">
                No documents uploaded yet.
              </div>
            )}
            {months.map((m) => (
              <div key={m.period}>
                <button
                  type="button"
                  onClick={() => toggle(m.period)}
                  aria-expanded={isOpen(m.period)}
                  className="flex w-full items-center gap-2 rounded px-1 py-1 text-left text-sm font-medium hover:bg-accent"
                >
                  {isOpen(m.period) ? (
                    <ChevronDown className="h-4 w-4" />
                  ) : (
                    <ChevronRight className="h-4 w-4" />
                  )}
                  <span className="flex-1">{monthLabel(m.period)}</span>
                  <span className="font-mono text-xs text-muted-foreground">{m.period}</span>
                </button>
                {isOpen(m.period) && (
                  <div className="ml-4 space-y-1 border-l pl-2">
                    <PartyFolder
                      period={m.period}
                      partyType="client"
                      parties={m.clients}
                      selection={selection}
                      onSelect={setSelection}
                    />
                    <PartyFolder
                      period={m.period}
                      partyType="vendor"
                      parties={m.vendors}
                      selection={selection}
                      onSelect={setSelection}
                    />
                  </div>
                )}
              </div>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm">
              {selection
                ? `${monthLabel(selection.period)} / ${PARTY_LABEL[selection.partyType]}${
                    selection.partyName ? ` / ${selection.partyName}` : ""
                  }`
                : "Select a folder"}
            </CardTitle>
          </CardHeader>
          <CardContent>
            {filesQuery.isError && <Alert variant="destructive">{filesQuery.error.message}</Alert>}
            {selection && files.length === 0 && !filesQuery.isLoading && (
              <div className="py-6 text-center text-sm text-muted-foreground">Empty folder.</div>
            )}
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
              {files.map((att) => {
                const link = documentLink(att);
                return (
                  <div key={att.id} className="overflow-hidden rounded-md border bg-card">
                    <a href={att.file_url} target="_blank" rel="noreferrer">
                      {att.content_type.startsWith("image/") ? (
                        <img
                          src={att.file_url}
                          alt={att.original_filename}
                          loading="lazy"
                          className="h-32 w-full object-cover"
                        />
                      ) : (
                        <div className="flex h-32 items-center justify-center bg-muted">
                          <FileText className="h-10 w-10 text-muted-foreground" />
                        </div>
                      )}
                    </a>
                    <div className="space-y-0.5 p-2 text-xs">
                      {link ? (
                        <Link to={link} className="font-mono font-semibold text-primary hover:underline">
                          {att.document_number}
                        </Link>
                      ) : (
                        <span className="font-mono font-semibold">{att.document_number}</span>
                      )}
                      {!selection?.partyName && <div className="truncate">{att.party_name}</div>}
                      <div className="truncate text-muted-foreground">{att.original_filename}</div>
                      <div className="text-muted-foreground">
                        {formatBytes(att.size_bytes)} • {att.uploaded_by_username}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
