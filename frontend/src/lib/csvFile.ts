export interface CsvFile {
  name: string;
  content: string;
}

/** The message can be shown to the user. */
export class CsvFileError extends Error {}

const NOT_READABLE = 'The file cannot be read. In Excel, save it as "CSV UTF-8" and choose it again.';
const IS_EXCEL =
  'This is an Excel file. In Excel, choose Save As and "CSV UTF-8", and choose the new file.';
const TOO_LARGE = "The file is too large. Split it into smaller files.";

function encodingOf(bytes: Uint8Array): string {
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return "utf-16le";
  if (bytes[0] === 0xfe && bytes[1] === 0xff) return "utf-16be";
  return "utf-8";
}

/** UTF-8, or UTF-16 with a byte order mark. Anything else is refused: guessing would garble
 *  Bangla text without a warning. */
function decodeCsv(bytes: Uint8Array): string {
  // "PK" starts a zip file, which .xlsx is.
  if (bytes[0] === 0x50 && bytes[1] === 0x4b && bytes[2] < 0x20) throw new CsvFileError(IS_EXCEL);
  let text: string;
  try {
    text = new TextDecoder(encodingOf(bytes), { fatal: true }).decode(bytes);
  } catch {
    throw new CsvFileError(NOT_READABLE);
  }
  if (text.includes("\0")) throw new CsvFileError(NOT_READABLE);
  if (!text.trim()) throw new CsvFileError("The file is empty.");
  return text;
}

/** Throws a `CsvFileError` when the file cannot be used. */
export async function readCsvFile(file: File, maxCharacters: number): Promise<CsvFile> {
  // A character takes at most 3 bytes for each unit of `length`.
  if (file.size > maxCharacters * 3 + 3) throw new CsvFileError(TOO_LARGE);
  let bytes: Uint8Array;
  try {
    bytes = new Uint8Array(await file.arrayBuffer());
  } catch {
    throw new CsvFileError("The file could not be opened. Close it in Excel and choose it again.");
  }
  const content = decodeCsv(bytes);
  if (content.length > maxCharacters) throw new CsvFileError(TOO_LARGE);
  return { name: file.name, content };
}
