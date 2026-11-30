import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { auditApi } from "../../api/endpoints";
import type { AuditLogEntry } from "../../api/types";
import { ErrorNote, Section, Skeleton } from "../../components/ui";

interface Filters {
  entity_type: string;
  entity_id: string;
  actor: string;
  action: string;
  source: string;
}

const EMPTY_FILTERS: Filters = {
  entity_type: "",
  entity_id: "",
  actor: "",
  action: "",
  source: "",
};

function formatTimestamp(iso: string): string {
  return new Date(iso).toLocaleString("en-IN");
}

/** Admin-only, read-only audit trail (Phase 59). */
export function AdminAudit() {
  const [entries, setEntries] = useState<AuditLogEntry[] | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [draft, setDraft] = useState<Filters>(EMPTY_FILTERS);
  const [applied, setApplied] = useState<Filters>(EMPTY_FILTERS);

  const load = useCallback(
    async (cursor?: string) => {
      setLoading(true);
      setError(null);
      try {
        const page = await auditApi.list({ ...applied, cursor });
        setEntries((previous) =>
          cursor ? [...(previous ?? []), ...page.items] : page.items,
        );
        setNextCursor(page.next_cursor);
      } catch (err) {
        setError(
          err instanceof ApiError ? err.message : String((err as Error).message),
        );
      } finally {
        setLoading(false);
      }
    },
    [applied],
  );

  useEffect(() => {
    void load();
  }, [load]);

  function setField(field: keyof Filters, value: string) {
    setDraft((current) => ({ ...current, [field]: value }));
  }

  return (
    <Section title="Audit log">
      <p className="muted">
        Every money and state mutation, newest first. The API is admin-only and
        keyset-paginated, so rows inserted while you page never shift or
        duplicate.
      </p>
      <ErrorNote message={error} />

      <form
        className="inline-form"
        onSubmit={(event) => {
          event.preventDefault();
          setApplied({ ...draft });
        }}
      >
        <input
          type="text"
          placeholder="Entity type (invoices…)"
          aria-label="Entity type"
          value={draft.entity_type}
          onChange={(e) => setField("entity_type", e.target.value)}
        />
        <input
          type="text"
          placeholder="Entity id"
          aria-label="Entity id"
          value={draft.entity_id}
          onChange={(e) => setField("entity_id", e.target.value)}
        />
        <input
          type="text"
          placeholder="Actor id or role"
          aria-label="Actor"
          value={draft.actor}
          onChange={(e) => setField("actor", e.target.value)}
        />
        <input
          type="text"
          placeholder="Action (insert/update…)"
          aria-label="Action"
          value={draft.action}
          onChange={(e) => setField("action", e.target.value)}
        />
        <input
          type="text"
          placeholder="Source (api/worker…)"
          aria-label="Source"
          value={draft.source}
          onChange={(e) => setField("source", e.target.value)}
        />
        <button type="submit" disabled={loading}>
          Apply filters
        </button>
        <button
          type="button"
          disabled={loading}
          onClick={() => {
            setDraft(EMPTY_FILTERS);
            setApplied(EMPTY_FILTERS);
          }}
        >
          Clear
        </button>
      </form>

      {entries === null ? (
        <Skeleton rows={4} />
      ) : (
        <table>
          <thead>
            <tr>
              <th>When</th>
              <th>Actor</th>
              <th>Action</th>
              <th>Entity</th>
              <th>Source</th>
              <th>State</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry) => (
              <tr key={entry.id}>
                <td>{formatTimestamp(entry.occurred_at)}</td>
                <td>
                  {entry.actor_role ?? "system"}
                  {entry.actor_id !== null && (
                    <div className="muted">
                      <code>{entry.actor_id.slice(0, 8)}</code>
                    </div>
                  )}
                </td>
                <td>{entry.action}</td>
                <td>
                  <code>{entry.entity_type}</code>
                  <div className="muted">
                    <code>{entry.entity_id.slice(0, 8)}</code>
                  </div>
                </td>
                <td>{entry.source}</td>
                <td>
                  {entry.after_state === null ? (
                    <span className="muted">—</span>
                  ) : (
                    <details>
                      <summary>after</summary>
                      <pre>{JSON.stringify(entry.after_state, null, 2)}</pre>
                    </details>
                  )}
                </td>
              </tr>
            ))}
            {entries.length === 0 && (
              <tr>
                <td colSpan={6} className="muted">
                  No audit rows match these filters.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}

      {nextCursor !== null && (
        <div style={{ marginTop: "0.75rem" }}>
          <button
            type="button"
            disabled={loading}
            onClick={() => void load(nextCursor)}
          >
            {loading ? "Loading…" : "Load more"}
          </button>
        </div>
      )}
    </Section>
  );
}
