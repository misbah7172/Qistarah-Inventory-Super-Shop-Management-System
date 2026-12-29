function escapeCsvCell(value: unknown): string {
  let str = value === null || value === undefined ? "" : String(value);
  // Neutralise spreadsheet formula injection (=, +, -, @, tab, CR) but keep plain numbers.
  if (/^[=+\-@\t\r]/.test(str) && Number.isNaN(Number(str))) {
    str = `'${str}`;
  }
  if (/[",\r\n]/.test(str)) {
    return `"${str.replace(/"/g, '""')}"`;
  }
  return str;
}

export function downloadCsvFile(
  filename: string,
  headers: string[],
  rows: Array<Record<string, unknown>>
): void {
  const headerLine = headers.map(escapeCsvCell).join(",");
  const dataLines = rows.map((row) =>
    headers.map((key) => escapeCsvCell(row[key])).join(",")
  );
  const csvContent = [headerLine, ...dataLines].join("\r\n");
  // The byte order mark lets Excel read Bangla text.
  const blob = new Blob(["\uFEFF", csvContent], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  URL.revokeObjectURL(url);
}
