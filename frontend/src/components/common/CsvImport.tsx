import { useMutation } from "@tanstack/react-query";
import { Download, FileUp, Upload } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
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
import { useAuth } from "@/features/auth/useAuth";
import { newKey } from "@/features/stock-counts/countApi";
import { ApiError, apiRequest, downloadApiFile } from "@/lib/api";
import { ALL_BRANCHES, BRANCH_HEADER, getActiveBranch, useOnBranchSwitch } from "@/lib/branch";
import { downloadCsvFile } from "@/lib/csvExport";
import { type CsvFile, CsvFileError, readCsvFile } from "@/lib/csvFile";
import { useCurrency } from "@/lib/currency";
import { businessToday } from "@/lib/prices";
import type { ImportCheck, ImportProblem } from "@/types/api";

/** The server reads at most this many characters. */
const MAX_CHARACTERS = 5_000_000;
const SHOWN_PROBLEMS = 200;
const FIRST_DATE = "2000-01-01";

type DateOrder = "dmy" | "mdy";

/** Everything a check or an import depends on. Each change makes a new request with a new key, so
 *  an answer belongs to the screen only while its key is the current one. */
interface ImportRequest {
  key: string;
  file: CsvFile;
  branch: string | null;
  date: string;
  dateOrder: DateOrder | null;
  option: boolean;
}

interface CsvImportProps<TResult> {
  /** `${path}/check` checks the file, `path` saves it. */
  path: string;
  /** Column heading of the problems: "Product" or "Account". */
  subject?: string;
  /** Asks for a date, sent as `as_of_date`. */
  dateLabel?: string;
  /** A yes/no choice, on by default. */
  option?: { field: string; label: string };
  /** Refused while "All branches" is selected. */
  needsOneBranch?: boolean;
  onImported: () => void;
  renderResult: (result: TResult) => ReactNode;
}

const count = (n: number, one: string, many: string) =>
  `${n.toLocaleString()} ${n === 1 ? one : many}`;

const isDateReady = (date: string) => date >= FIRST_DATE && date <= businessToday();

/** The request may have been saved although no answer arrived. */
const isUnknown = (error: Error | null) =>
  error !== null && !(error instanceof ApiError && error.status < 500);

function send<T>(path: string, request: ImportRequest, body: object, save: boolean): Promise<T> {
  const headers: Record<string, string> = save ? { "Idempotency-Key": request.key } : {};
  if (request.branch) headers[BRANCH_HEADER] = request.branch;
  return apiRequest<T>(save ? path : `${path}/check`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
}

/** Choose a file, check it, show its problems, import it. */
export function CsvImport<TResult>({
  path,
  subject = "Product",
  dateLabel,
  option,
  needsOneBranch = false,
  onImported,
  renderResult,
}: CsvImportProps<TResult>) {
  const { defaultBranchId } = useAuth();
  const id = useId();
  const fileInput = useRef<HTMLInputElement>(null);
  const resultBox = useRef<HTMLDivElement>(null);
  const picks = useRef(0);

  const [branch, setBranch] = useState(() => getActiveBranch() ?? defaultBranchId);
  const [date, setDate] = useState(businessToday);
  const [optionOn, setOptionOn] = useState(true);
  const [request, setRequest] = useState<ImportRequest | null>(null);
  const [reading, setReading] = useState(false);
  const [fileError, setFileError] = useState("");
  // An import without an answer, although the file or a choice was changed since.
  const [maybeSaved, setMaybeSaved] = useState(false);

  const bodyOf = (r: ImportRequest) => ({
    csv_content: r.file.content,
    file_name: r.file.name,
    ...(dateLabel && { as_of_date: r.date }),
    ...(r.dateOrder && { date_order: r.dateOrder }),
    ...(option && { [option.field]: r.option }),
  });

  // "always": without a connection fail at once, instead of sending it some time later.
  const checkMut = useMutation<ImportCheck, Error, ImportRequest>({
    networkMode: "always",
    mutationFn: (r) => send<ImportCheck>(path, r, bodyOf(r), false),
  });
  const importMut = useMutation<TResult, Error, ImportRequest>({
    networkMode: "always",
    mutationFn: (r) => send<TResult>(path, r, bodyOf(r), true),
    onSuccess: () => {
      setMaybeSaved(false);
      onImported();
    },
    onError: (error) => {
      if (isUnknown(error)) setMaybeSaved(true);
      else if (error instanceof ApiError && error.status !== 401) setMaybeSaved(false);
    },
  });

  const importing = importMut.isPending;
  const done = importMut.isSuccess;

  const start = (next: Omit<ImportRequest, "key">) => {
    const fresh = { ...next, key: newKey() };
    importMut.reset();
    setRequest(fresh);
    const blocked = needsOneBranch && fresh.branch === ALL_BRANCHES;
    if (!blocked && (!dateLabel || isDateReady(fresh.date))) checkMut.mutate(fresh);
  };
  const change = (patch: Partial<Omit<ImportRequest, "key" | "file">>) => {
    if (request) start({ ...request, ...patch });
  };

  useOnBranchSwitch(() => {
    const next = getActiveBranch() ?? defaultBranchId;
    setBranch(next);
    // A running import keeps its branch and its answer.
    if (!importing && !done) change({ branch: next });
  });

  useEffect(() => {
    if (done) resultBox.current?.focus();
  }, [done]);

  const pick = async (chosen: File | undefined) => {
    if (!chosen) return;
    const pickNumber = ++picks.current;
    importMut.reset();
    setRequest(null);
    setFileError("");
    setReading(true);
    try {
      const file = await readCsvFile(chosen, MAX_CHARACTERS);
      if (pickNumber !== picks.current) return; // another file was chosen meanwhile
      start({
        file,
        branch: getActiveBranch() ?? defaultBranchId,
        date,
        dateOrder: null,
        option: optionOn,
      });
    } catch (error) {
      if (pickNumber !== picks.current) return;
      setFileError(error instanceof CsvFileError ? error.message : "The file cannot be read.");
    }
    setReading(false);
  };

  const branchBlocked = needsOneBranch && branch === ALL_BRANCHES;
  const dateReady = !dateLabel || isDateReady(date);
  const isCurrent = request !== null && request.branch === branch && dateReady && !branchBlocked;
  const isAnswered = isCurrent && checkMut.variables?.key === request.key;
  const checking = isAnswered && checkMut.isPending;
  const check = isAnswered ? checkMut.data : undefined;
  const checkError = isAnswered ? checkMut.error : null;
  const importError = importMut.error;
  const unknown = isUnknown(importError);
  const canRepeat = unknown && isCurrent;
  const askDateOrder = !!check?.needs_date_order && !request?.dateOrder;
  const clean = !!check && check.problem_count === 0 && !askDateOrder;
  const canImport = clean && !importing && (!importError || canRepeat);
  const mustCheckAgain =
    !!request && !importing && !checking && dateReady && !branchBlocked &&
    (!!checkError || (!!importError && !unknown) || request.branch !== branch);

  if (done) {
    return (
      <div className="space-y-3">
        <div ref={resultBox} tabIndex={-1} className="rounded-md focus-visible:outline-none">
          <Alert variant="success">{renderResult(importMut.data)}</Alert>
        </div>
        <Button
          variant="outline"
          onClick={() => {
            importMut.reset();
            setRequest(null);
          }}
        >
          Import another file
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {branchBlocked && <Alert>Select one branch at the top before you import this file.</Alert>}

      {dateLabel && (
        <div className="max-w-xs space-y-1.5">
          <Label htmlFor={`${id}-date`}>{dateLabel}</Label>
          <Input
            id={`${id}-date`}
            type="date"
            min={FIRST_DATE}
            max={businessToday()}
            value={date}
            disabled={importing || reading}
            aria-invalid={!dateReady}
            aria-describedby={dateReady ? undefined : `${id}-date-error`}
            onChange={(e) => {
              setDate(e.target.value);
              change({ date: e.target.value });
            }}
          />
          {!dateReady && (
            <p id={`${id}-date-error`} className="text-xs text-destructive">
              Choose today or an earlier date.
            </p>
          )}
        </div>
      )}

      {option && (
        <label className="flex items-start gap-2 text-sm">
          <input
            type="checkbox"
            className="mt-0.5 h-4 w-4"
            checked={optionOn}
            disabled={importing || reading}
            onChange={(e) => {
              setOptionOn(e.target.checked);
              change({ option: e.target.checked });
            }}
          />
          {option.label}
        </label>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <input
          ref={fileInput}
          type="file"
          accept=".csv,text/csv"
          className="hidden"
          onChange={(e) => {
            const chosen = e.target.files?.[0];
            void pick(chosen);
            // Else the browser ignores choosing the same, corrected file again.
            e.target.value = "";
          }}
        />
        <Button
          variant="outline"
          disabled={importing || branchBlocked}
          onClick={() => fileInput.current?.click()}
        >
          <FileUp className="h-4 w-4" />
          {request ? "Choose another file" : "Choose a file"}
        </Button>
        {request && <span className="break-all text-sm">{request.file.name}</span>}
      </div>

      {fileError && <Alert variant="destructive">{fileError}</Alert>}

      {(askDateOrder || request?.dateOrder) && (
        <fieldset className="space-y-2 rounded-md border p-3 text-sm" disabled={importing}>
          <legend className="px-1 font-medium">How are dates written in this file?</legend>
          {(
            [
              ["dmy", "Day first: 31/12/2027 is 31 December 2027"],
              ["mdy", "Month first: 12/31/2027 is 31 December 2027"],
            ] as const
          ).map(([value, label]) => (
            <label key={value} className="flex items-center gap-2">
              <input
                type="radio"
                name={`${id}-order`}
                className="h-4 w-4"
                checked={request?.dateOrder === value}
                onChange={() => change({ dateOrder: value })}
              />
              {label}
            </label>
          ))}
        </fieldset>
      )}

      {/* Always present, so that screen readers announce each new text. */}
      <div role="status" aria-live="polite" className="text-sm font-medium">
        {(reading || checking) && "Checking... nothing is saved yet."}
        {importing && "Importing... this can take a minute. Keep this page open."}
        {!checking && askDateOrder && "Answer the question about dates to go on."}
        {!checking && !askDateOrder && !!check?.problem_count && (
          <span className="text-destructive">
            {count(check.problem_count, "problem", "problems")}. Nothing was saved. Correct the file
            and choose it again.
          </span>
        )}
        {!importing && clean &&
          (check.rows === 1 ? "1 row is correct." : `${check.rows.toLocaleString()} rows are correct.`)}
      </div>

      {check && !askDateOrder && check.problem_count > 0 && (
        <ProblemList check={check} subject={subject} fileName={request?.file.name ?? ""} />
      )}
      {clean && <CheckSummary check={check} subject={subject} />}

      {checkError && (
        <Alert variant="destructive">
          {isUnknown(checkError)
            ? "The file could not be checked. Nothing was saved. Look at your connection and try again."
            : checkError.message}
        </Alert>
      )}
      {importError && (canRepeat || !unknown) && (
        <Alert variant={canRepeat ? "warning" : "destructive"}>
          {canRepeat
            ? "We do not know if it was saved. Press Import again; it will not be saved twice."
            : importError.message}
        </Alert>
      )}
      {maybeSaved && !canRepeat && !importing && (
        <Alert variant="warning">
          We do not know if your last import was saved. Look at what is there before you import
          again.
        </Alert>
      )}

      <div className="flex flex-wrap gap-2">
        {mustCheckAgain && (
          <Button variant="outline" onClick={() => change({ branch })}>
            Check again
          </Button>
        )}
        <Button
          disabled={!canImport}
          onClick={() => {
            if (request && canImport) importMut.mutate(request);
          }}
        >
          <Upload className="h-4 w-4" />
          {importing ? "Importing..." : "Import"}
        </Button>
      </div>
    </div>
  );
}

function ProblemList({
  check,
  subject,
  fileName,
}: {
  check: ImportCheck;
  subject: string;
  fileName: string;
}) {
  const { problems, problem_count: total } = check;
  const shown = problems.slice(0, SHOWN_PROBLEMS);
  const download = () =>
    downloadCsvFile(
      `problems-${fileName.replace(/\.[^.]*$/, "")}.csv`,
      ["Row", "Column", subject, "Value", "Problem"],
      problems.map((p) => ({
        Row: p.row ?? "Whole file",
        Column: p.column,
        [subject]: p.sku,
        Value: p.value,
        Problem: p.message,
      }))
    );
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
        <Button variant="outline" size="sm" onClick={download}>
          <Download className="h-3.5 w-3.5" />
          Download problem list
        </Button>
        {total > shown.length && (
          <span>
            The first {shown.length} are shown
            {total > problems.length && `; the list has the first ${problems.length.toLocaleString()}`}.
          </span>
        )}
      </div>
      <div className="max-h-96 overflow-auto rounded-md border">
        <ProblemTable rows={shown} subject={subject} heading="Problem" />
      </div>
    </div>
  );
}

function ProblemTable({
  rows,
  subject,
  heading,
}: {
  rows: ImportProblem[];
  subject: string;
  heading: string;
}) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead className="w-24">Row</TableHead>
          <TableHead>Column</TableHead>
          <TableHead>{subject}</TableHead>
          <TableHead>{heading}</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((p, index) => (
          <TableRow key={index}>
            <TableCell>{p.row ?? "Whole file"}</TableCell>
            <TableCell className="font-mono text-xs">{p.column}</TableCell>
            <TableCell className="font-mono text-xs">{p.sku}</TableCell>
            <TableCell>{p.message}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function CheckSummary({ check, subject }: { check: ImportCheck; subject: string }) {
  const { symbol } = useCurrency();
  const warnings = check.warnings.slice(0, SHOWN_PROBLEMS);
  return (
    <div className="space-y-3 text-sm">
      {check.notes.length > 0 && (
        <ul className="list-disc space-y-1 pl-5">
          {check.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
      {check.warehouses.length > 0 && (
        <div className="overflow-x-auto rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Warehouse</TableHead>
                <TableHead>Branch</TableHead>
                <TableHead className="text-right">Rows</TableHead>
                <TableHead className="text-right">Value</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {check.warehouses.map((w) => (
                <TableRow key={`${w.branch_code}|${w.warehouse_code}`}>
                  <TableCell className="font-mono text-xs">{w.warehouse_code}</TableCell>
                  <TableCell className="font-mono text-xs">{w.branch_code}</TableCell>
                  <TableCell className="text-right">{w.rows.toLocaleString()}</TableCell>
                  <TableCell className="text-right">{formatCurrency(w.value, symbol)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {check.total_value !== null && (
        <p>
          Total value: <strong>{formatCurrency(check.total_value, symbol)}</strong>
        </p>
      )}
      {check.warning_count > 0 && (
        <details className="rounded-md border border-amber-200 bg-amber-50 p-3 text-amber-900">
          <summary className="cursor-pointer font-medium">
            {count(check.warning_count, "row looks", "rows look")} unusual. You can import, but
            please look first.
          </summary>
          <div className="mt-2 max-h-72 overflow-auto rounded-md border bg-card text-foreground">
            <ProblemTable rows={warnings} subject={subject} heading="Please look at" />
          </div>
          {check.warning_count > warnings.length && (
            <p className="mt-2 text-xs">The first {warnings.length} are shown.</p>
          )}
        </details>
      )}
    </div>
  );
}

/** A download from the server that shows its error next to the button. */
export function DownloadButton({
  path,
  fileName,
  children,
}: {
  path: string;
  fileName: string;
  children: ReactNode;
}) {
  const mutation = useMutation<void, Error>({ mutationFn: () => downloadApiFile(path, fileName) });
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        disabled={mutation.isPending}
        onClick={() => mutation.mutate()}
      >
        <Download className="h-3.5 w-3.5" />
        {mutation.isPending ? "Downloading..." : children}
      </Button>
      {mutation.isError && (
        <span role="alert" className="text-sm text-destructive">
          {mutation.error instanceof ApiError
            ? mutation.error.message
            : "No connection. Please try again."}
        </span>
      )}
    </>
  );
}
