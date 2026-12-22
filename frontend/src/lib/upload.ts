/** Client-side guard for bank-statement uploads.
 *
 * Mirrors the backend contract: ``StatementImportRequest.content`` accepts at
 * most 2,000,000 characters (app/schemas/reconciliation.py), and the nginx
 * edge gives this one route 4 MB because JSON escaping can expand the body.
 * Rejecting oversized files here avoids reading megabytes into memory and
 * produces a useful message instead of a bare nginx 413.
 *
 * Accepted formats (Sprint 4): CSV, ISO 20022 camt.053 XML and OFX
 * (``.ofx`` / ``.qfx``). The backend detects the format from the content, not
 * the extension, so this list is a UX guard rather than a security boundary.
 */
export const MAX_STATEMENT_BYTES = 2_000_000;
export const STATEMENT_EXTENSIONS = [".csv", ".xml", ".ofx", ".qfx"] as const;

export function isStatementFilename(name: string): boolean {
  const lower = name.toLowerCase();
  return STATEMENT_EXTENSIONS.some((extension) => lower.endsWith(extension));
}

/** Returns an operator-facing error, or null when the file is acceptable. */
export function validateStatementFile(file: {
  name: string;
  size: number;
}): string | null {
  if (!isStatementFilename(file.name)) {
    return "Choose a .csv, .xml or .ofx bank statement.";
  }
  if (file.size === 0) {
    return "The chosen file is empty.";
  }
  if (file.size > MAX_STATEMENT_BYTES) {
    const megabytes = (file.size / 1_000_000).toFixed(1);
    return `That file is ${megabytes} MB; the limit is 2 MB.`;
  }
  return null;
}
