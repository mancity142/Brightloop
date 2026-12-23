import { useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { alertsApi } from "../../api/endpoints";
import type { AlertEvent } from "../../api/types";
import {
  EmptyState,
  ErrorNote,
  Section,
  Skeleton,
  StatCard,
  StatusBadge,
} from "../../components/ui";

const PAGE_SIZE = 25;

interface Filters {
  status: "" | "firing" | "resolved";
  alertname: string;
}

const EMPTY_FILTERS: Filters = { status: "", alertname: "" };

function formatTimestamp(iso: string | null): string {
  if (iso === null) return "-";
  return new Date(iso).toLocaleString("en-IN");
}

function alertSummary(alert: AlertEvent): string | null {
  return alert.annotations.summary ?? alert.annotations.description ?? null;
}

/**
 * Staff/admin alert log (Sprint 4). Read-only view over the operational
 * notifications recorded by the authenticated Alertmanager webhook receiver.
 * The rows are infrastructure telemetry, not money or customer state.
 */
export function AdminAlerts() {
  const [items, setItems] = useState<AlertEvent[] | null>(null);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS);
  const [draft, setDraft] = useState<Filters>(EMPTY_FILTERS);
  const [pagingEnabled, setPagingEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    alertsApi
      .list({ ...filters, limit: PAGE_SIZE, offset })
      .then((page) => {
        if (cancelled) return;
        setItems(page.items);
        setTotal(page.total);
        setPagingEnabled(page.paging_enabled);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof ApiError ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [filters, offset]);

  const rows = items ?? [];
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const pageNumber = Math.floor(offset / PAGE_SIZE) + 1;
  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = Math.min(offset + rows.length, total);

  return (
    <Section title="Alert log">
      <p className="muted">
        Alertmanager notifications recorded by the authenticated webhook
        receiver, newest first. Staff and admins can read this operational
        history; ingesting never changes billing, money or customer state.
        Rows older than the configured retention window are pruned by the
        worker.
      </p>

      <div className="stat-grid">
        <StatCard
          label="Matching alerts"
          value={total}
          note={
            filters.status === "" && filters.alertname === ""
              ? "All recorded firing and resolved notifications."
              : "Current status and alert-name filters."
          }
        />
        <StatCard
          label="Showing"
          value={total === 0 ? "0" : `${rangeStart}-${rangeEnd}`}
          note={`Page size ${PAGE_SIZE}.`}
        />
        <StatCard
          label="Page"
          value={`${pageNumber} of ${pageCount}`}
          note="Offset paging, newest notifications first."
        />
        <StatCard
          label="Outbound paging"
          value={pagingEnabled ? "Configured" : "Log only"}
          note={
            pagingEnabled
              ? "New alerts are queued durably and delivered by the worker with retries."
              : "Set ALERT_PAGING_WEBHOOK_URL to enable optional outbound paging."
          }
        />
      </div>

      <form
        className="inline-form"
        onSubmit={(event) => {
          event.preventDefault();
          setFilters({
            status: draft.status,
            alertname: draft.alertname.trim(),
          });
          setOffset(0);
        }}
      >
        <label htmlFor="alert-status">Status</label>
        <select
          id="alert-status"
          value={draft.status}
          onChange={(event) =>
            setDraft((current) => ({
              ...current,
              status: event.target.value as Filters["status"],
            }))
          }
        >
          <option value="">All statuses</option>
          <option value="firing">Firing</option>
          <option value="resolved">Resolved</option>
        </select>
        <label htmlFor="alert-name">Alert name</label>
        <input
          id="alert-name"
          type="text"
          placeholder="e.g. BrightloopBackupStale"
          value={draft.alertname}
          onChange={(event) =>
            setDraft((current) => ({
              ...current,
              alertname: event.target.value,
            }))
          }
        />
        <button type="submit" disabled={loading}>
          Apply filters
        </button>
        <button
          type="button"
          disabled={loading}
          onClick={() => {
            setDraft(EMPTY_FILTERS);
            setFilters(EMPTY_FILTERS);
            setOffset(0);
          }}
        >
          Clear
        </button>
      </form>

      <ErrorNote message={error} />

      {items === null && error === null ? (
        <Skeleton rows={5} />
      ) : rows.length === 0 ? (
        <EmptyState
          title="No alerts recorded"
          hint={
            filters.status !== "" || filters.alertname !== ""
              ? "No notifications match these filters."
              : "Once Alertmanager delivers to the webhook receiver, firing and resolved notifications appear here."
          }
        />
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Received</th>
                <th>Status</th>
                <th>Alert</th>
                <th>Severity</th>
                <th>Timing</th>
                <th>Fingerprint</th>
                <th>Context</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((alert) => {
                const summary = alertSummary(alert);
                return (
                  <tr key={alert.id}>
                    <td>{formatTimestamp(alert.received_at)}</td>
                    <td>
                      <StatusBadge value={alert.status} />
                    </td>
                    <td>
                      <strong>{alert.alertname}</strong>
                      {summary !== null && (
                        <div className="muted">{summary}</div>
                      )}
                    </td>
                    <td>
                      <StatusBadge value={alert.severity ?? "unknown"} />
                    </td>
                    <td>
                      <div>Start {formatTimestamp(alert.starts_at)}</div>
                      <div className="muted">
                        End {formatTimestamp(alert.ends_at)}
                      </div>
                    </td>
                    <td>
                      <code title={alert.fingerprint}>
                        {alert.fingerprint.slice(0, 16)}
                      </code>
                      <div className="muted">via {alert.receiver}</div>
                    </td>
                    <td>
                      <details>
                        <summary>Labels &amp; annotations</summary>
                        <pre>
                          {JSON.stringify(
                            {
                              labels: alert.labels,
                              annotations: alert.annotations,
                              group_key: alert.group_key,
                              generator_url: alert.generator_url,
                            },
                            null,
                            2,
                          )}
                        </pre>
                      </details>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <div className="pager">
        <span className="muted">
          {total === 0
            ? "No matching alerts"
            : `Showing alerts ${rangeStart}-${rangeEnd} of ${total}`}
        </span>
        <span className="spacer" />
        <button
          type="button"
          aria-label="Previous page"
          disabled={loading || offset === 0}
          onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
        >
          Previous
        </button>
        <button
          type="button"
          aria-label="Next page"
          disabled={loading || offset + PAGE_SIZE >= total}
          onClick={() => setOffset(offset + PAGE_SIZE)}
        >
          Next
        </button>
      </div>
    </Section>
  );
}
