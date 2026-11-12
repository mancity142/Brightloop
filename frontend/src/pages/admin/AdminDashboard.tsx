import { useEffect, useState } from "react";

import { api } from "../../api/client";
import { ErrorNote, Section } from "../../components/ui";
import { formatMoney, titleCase } from "../../lib/format";

interface AnalyticsSnapshot {
  as_of: string;
  subscription_counts: Record<string, number>;
  mrr_by_currency: { currency: string; amount_minor: number }[];
  revenue_this_month_by_currency: { currency: string; amount_minor: number }[];
  open_receivables_by_currency: { currency: string; amount_minor: number }[];
  overdue_invoices: number;
}

function AmountList({
  entries,
}: {
  entries: { currency: string; amount_minor: number }[];
}) {
  if (entries.length === 0) return <span className="muted">-</span>;
  return (
    <div>
      {entries.map((entry) => (
        <div key={entry.currency}>
          {formatMoney(entry.amount_minor, entry.currency)}
        </div>
      ))}
    </div>
  );
}

export function AdminDashboard() {
  const [snapshot, setSnapshot] = useState<AnalyticsSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .get<AnalyticsSnapshot>("/admin/analytics")
      .then((data) => {
        if (!cancelled) setSnapshot(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(String((err as Error).message));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (error !== null) return <ErrorNote message={error} />;
  if (snapshot === null) return <p className="muted">Loading dashboard…</p>;

  return (
    <>
      <Section title="Finance snapshot">
        <p className="muted">
          As of {new Date(snapshot.as_of).toLocaleString("en-IN")}. All figures
          come from committed records; nothing is estimated.
        </p>
        <table>
          <thead>
            <tr>
              <th>Metric</th>
              <th>Value</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>MRR (monthly recurring revenue)</td>
              <td>
                <AmountList entries={snapshot.mrr_by_currency} />
              </td>
            </tr>
            <tr>
              <td>Revenue collected this month</td>
              <td>
                <AmountList entries={snapshot.revenue_this_month_by_currency} />
              </td>
            </tr>
            <tr>
              <td>Open receivables</td>
              <td>
                <AmountList entries={snapshot.open_receivables_by_currency} />
              </td>
            </tr>
            <tr>
              <td>Overdue invoices</td>
              <td>{snapshot.overdue_invoices}</td>
            </tr>
          </tbody>
        </table>
      </Section>
      <Section title="Subscriptions by status">
        <table>
          <thead>
            <tr>
              <th>Status</th>
              <th>Count</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(snapshot.subscription_counts).map(([status, count]) => (
              <tr key={status}>
                <td>{titleCase(status)}</td>
                <td>{count}</td>
              </tr>
            ))}
            {Object.keys(snapshot.subscription_counts).length === 0 && (
              <tr>
                <td colSpan={2} className="muted">
                  No subscriptions yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Section>
    </>
  );
}
