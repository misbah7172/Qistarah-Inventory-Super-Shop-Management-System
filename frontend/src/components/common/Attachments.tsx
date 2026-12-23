import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Paperclip, Trash2, Upload, X } from "lucide-react";
import { useRef, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ApiError, apiRequest } from "@/lib/api";
import type { Attachment, AttachmentEntityType } from "@/types/api";

/** File types the server accepts (images are converted to WebP, PDFs kept). */
export const ATTACHMENT_ACCEPT =
  "image/jpeg,image/png,image/webp,image/gif,image/bmp,image/tiff,application/pdf";

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function attachmentsKey(entityType: AttachmentEntityType, entityId: string) {
  return ["attachments", entityType, entityId] as const;
}

export async function uploadAttachment(
  entityType: AttachmentEntityType,
  entityId: string,
  file: File
): Promise<Attachment> {
  const body = new FormData();
  body.append("file", file);
  return apiRequest<Attachment>(`/attachments/documents/${entityType}/${entityId}`, {
    method: "POST",
    body,
  });
}

/** Upload several files; returns "name: reason" for each one that failed. */
export async function uploadAttachments(
  entityType: AttachmentEntityType,
  entityId: string,
  files: File[]
): Promise<string[]> {
  const failed: string[] = [];
  for (const file of files) {
    try {
      await uploadAttachment(entityType, entityId, file);
    } catch (err) {
      failed.push(`${file.name}: ${err instanceof Error ? err.message : "upload failed"}`);
    }
  }
  return failed;
}

/** File chooser for a document that does not exist yet (files are uploaded after saving). */
export function AttachmentPicker({
  files,
  onChange,
  label = "Attach invoice image / PDF",
}: {
  files: File[];
  onChange: (files: File[]) => void;
  label?: string;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div className="space-y-1.5">
      <input
        ref={inputRef}
        type="file"
        accept={ATTACHMENT_ACCEPT}
        multiple
        className="hidden"
        onChange={(e) => {
          const picked = Array.from(e.target.files ?? []);
          if (picked.length) onChange([...files, ...picked]);
          e.target.value = "";
        }}
      />
      <Button type="button" variant="outline" size="sm" onClick={() => inputRef.current?.click()}>
        <Paperclip className="h-3.5 w-3.5" />
        {label}
      </Button>
      {files.length > 0 && (
        <ul className="space-y-1 text-xs">
          {files.map((f, idx) => (
            <li key={`${f.name}-${idx}`} className="flex items-center gap-2">
              <FileText className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <span className="truncate">{f.name}</span>
              <span className="text-muted-foreground">{formatBytes(f.size)}</span>
              <button
                type="button"
                className="ml-auto text-muted-foreground hover:text-destructive"
                aria-label={`Remove ${f.name}`}
                onClick={() => onChange(files.filter((_, i) => i !== idx))}
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function AttachmentTile({
  att,
  canDelete,
  onDelete,
}: {
  att: Attachment;
  canDelete: boolean;
  onDelete: () => void;
}) {
  const isImage = att.content_type.startsWith("image/");
  return (
    <div className="group relative w-32 overflow-hidden rounded-md border bg-card">
      <a href={att.file_url} target="_blank" rel="noreferrer" title={att.original_filename}>
        {isImage ? (
          <img
            src={att.file_url}
            alt={att.original_filename}
            loading="lazy"
            className="h-24 w-full object-cover"
          />
        ) : (
          <div className="flex h-24 items-center justify-center bg-muted">
            <FileText className="h-8 w-8 text-muted-foreground" />
          </div>
        )}
      </a>
      <div className="space-y-0.5 p-1.5 text-[11px]">
        <div className="truncate font-medium">{att.original_filename}</div>
        <div className="text-muted-foreground">
          {formatBytes(att.size_bytes)}
          {isImage && att.original_size_bytes > att.size_bytes && (
            <> (was {formatBytes(att.original_size_bytes)})</>
          )}
        </div>
      </div>
      {canDelete && (
        <button
          type="button"
          onClick={onDelete}
          aria-label={`Delete ${att.original_filename}`}
          className="absolute right-1 top-1 rounded bg-background/90 p-1 text-destructive opacity-0 shadow transition-opacity group-hover:opacity-100 focus:opacity-100"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      )}
    </div>
  );
}

/** Attachments of a saved document: thumbnails, upload, delete. */
export function AttachmentsPanel({
  entityType,
  entityId,
  canWrite,
  title = "Attachments",
}: {
  entityType: AttachmentEntityType;
  entityId: string;
  canWrite: boolean;
  title?: string;
}) {
  const queryClient = useQueryClient();
  const inputRef = useRef<HTMLInputElement>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const key = attachmentsKey(entityType, entityId);

  const listQuery = useQuery({
    queryKey: key,
    queryFn: () =>
      apiRequest<Attachment[]>(`/attachments/documents/${entityType}/${entityId}`),
  });

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: key });
    queryClient.invalidateQueries({ queryKey: ["attachments", "folders"] });
    queryClient.invalidateQueries({ queryKey: ["attachments", "browse"] });
  };

  const uploadMut = useMutation<string[], ApiError, File[]>({
    mutationFn: (files) => uploadAttachments(entityType, entityId, files),
    onSuccess: (failed) => {
      setErrors(failed);
      refresh();
    },
  });

  const deleteMut = useMutation<void, ApiError, Attachment>({
    mutationFn: (att) => apiRequest<void>(att.file_url.replace(/^\/api/, ""), { method: "DELETE" }),
    onSuccess: refresh,
    onError: (err) => setErrors([err.message]),
  });

  const items = listQuery.data ?? [];

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-semibold">
          <Paperclip className="h-3.5 w-3.5" />
          {title} ({items.length})
        </div>
        {canWrite && (
          <>
            <input
              ref={inputRef}
              type="file"
              accept={ATTACHMENT_ACCEPT}
              multiple
              className="hidden"
              onChange={(e) => {
                const picked = Array.from(e.target.files ?? []);
                if (picked.length) uploadMut.mutate(picked);
                e.target.value = "";
              }}
            />
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={uploadMut.isPending}
              onClick={() => inputRef.current?.click()}
            >
              <Upload className="h-3.5 w-3.5" />
              {uploadMut.isPending ? "Uploading..." : "Upload"}
            </Button>
          </>
        )}
      </div>
      {listQuery.isError && <Alert variant="destructive">{listQuery.error.message}</Alert>}
      {errors.length > 0 && (
        <Alert variant="destructive">
          {errors.map((e) => (
            <div key={e}>{e}</div>
          ))}
        </Alert>
      )}
      {items.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {items.map((att) => (
            <AttachmentTile
              key={att.id}
              att={att}
              canDelete={canWrite}
              onDelete={() => {
                if (window.confirm(`Remove ${att.original_filename}?`)) deleteMut.mutate(att);
              }}
            />
          ))}
        </div>
      )}
    </div>
  );
}
