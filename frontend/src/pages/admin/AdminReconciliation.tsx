import { useCallback, useEffect, useState, type ChangeEvent } from "react";

import { ApiError } from "../../api/client";
import { reconciliationApi } from "../../api/endpoints";
import type { BankStatement } from "../../api/types";
import { ErrorNote, Section, Skeleton, StatusBadge } from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";
import { validateStatementFile } from "../../lib/upload";

const STATUS_LABELS: Record<string, string> = {
  matched: "Matched",
  unmatched: "Unmatched",
  ambiguous: "Ambiguous",
  amount_mismatch: "Amount mismatch",
};

function rowStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function AdminReconciliation() {
  const [statements, setStatements] = useState<BankStatement[] | null>(null);
  const [lastImport, setLastImport] = useState<BankStatement | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async () => {
    try {
      setStatements(await reconciliationApi.listStatements());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  function onFileChosen(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    void importStatement(file);
    // Allow re-choosing the same file after a failed attempt.
    event.target.value = "";
  }

  async function importStatement(file: File) {
    const invalid = validateStatementFile(file);
    if (invalid !== null) {
      setError(invalid);
      return;
    }
    setError(null);
    setBusy(true);
    try {
      const content = await file.text();
      const statement = await reconciliationApi.importStatement(file.name, content);
      setLastImport(statement);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section title="Bank reconciliation">
      <ErrorNote message={error} />
      <p className="muted">
        Upload a bank statement: CSV with the columns
        <code> date, description, amount_minor, currency </code>
        (ISO dates, integer minor units), ISO 20022 <code>camt.053</code> XML,
        or OFX (1.x SGML or 2.x XML). The format is detected from the content;
        only booked credit entries are imported (debits and pending entries are
        skipped). Matched rows are recorded as manual payments; everything else
        is flagged for review - nothing is guessed.
      </p>
      <input
        type="file"
        accept=".csv,.xml,.ofx,.qfx,text/csv,application/xml,text/xml"
        disabled={busy}
        onChange={onFileChosen}
      />
      {busy && <p className="muted">Importing…</p>}

      {lastImport && (
        <div>
          <h3>
            Imported {lastImport.filename} ({lastImport.row_count} rows)
          </h3>
          {lastImport.status_counts && (
            <p>
              {Object.entries(lastImport.status_counts)
                .map(([status, count]) => `${rowStatusLabel(status)}: ${count}`)
                .join(" · ")}
              {lastImport.recorded_payments_minor !== undefined && (
                <>
                  {" "}
                  · recorded payments:{" "}
                  <strong>
                    {formatMoney(lastImport.recorded_payments_minor, "INR")}
                  </strong>
                </>
              )}
            </p>
          )}
          <table>
            <thead>
              <tr>
                <th>Line</th>
                <th>Date</th>
                <th>Description</th>
                <th>Amount</th>
                <th>Status</th>
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              {(lastImport.rows ?? []).map((row) => (
                <tr key={row.id}>
                  <td>{row.line_number}</td>
                  <td>{formatDate(row.occurred_on)}</td>
                  <td>{row.description}</td>
                  <td>{formatMoney(row.amount_minor, row.currency)}</td>
                  <td>
                    <StatusBadge value={row.status} />
                  </td>
                  <td className="muted">{row.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h3>Import history</h3>
      {statements === null ? (
        <Skeleton rows={3} />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Filename</th>
              <th>Rows</th>
              <th>Imported at</th>
            </tr>
          </thead>
          <tbody>
            {statements.map((statement) => (
              <tr key={statement.id}>
                <td>
                  <code>{statement.filename}</code>
                </td>
                <td>{statement.row_count}</td>
                <td>{formatDate(statement.created_at)}</td>
              </tr>
            ))}
            {statements.length === 0 && (
              <tr>
                <td colSpan={3} className="muted">
                  No statements imported yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}
    </Section>
  );
}
