import { useEffect, useState } from "react";

import { api } from "../../api/client";
import {
  BarList,
  ErrorNote,
  Section,
  Skeleton,
  StatCard,
} from "../../components/ui";
import { formatMoney } from "../../lib/format";

interface AnalyticsSnapshot {
  as_of: string;
  subscription_counts: Record<string, number>;
  mrr_by_currency: { currency: string; amount_minor: number }[];
  revenue_this_month_by_currency: { currency: string; amount_minor: number }[];
  open_receivables_by_currency: { currency: string; amount_minor: number }[];
  overdue_invoices: number;
}

function amountsText(
  entries: { currency: string; amount_minor: number }[],
): string {
  if (entries.length === 0) return "-";
  return entries
    .map((entry) => formatMoney(entry.amount_minor, entry.currency))
    .join(" + ");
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
  if (snapshot === null) return <Skeleton rows={4} />;

  return (
    <>
      <Section title="Finance snapshot">
        <p className="muted">
          As of {new Date(snapshot.as_of).toLocaleString("en-IN")}. All figures
          come from committed records; nothing is estimated.
        </p>
        <div className="stat-grid">
          <StatCard
            label="MRR (monthly recurring revenue)"
            value={amountsText(snapshot.mrr_by_currency)}
          />
          <StatCard
            label="Revenue collected this month"
            value={amountsText(snapshot.revenue_this_month_by_currency)}
          />
          <StatCard
            label="Open receivables"
            value={amountsText(snapshot.open_receivables_by_currency)}
          />
          <StatCard
            label="Overdue invoices"
            value={snapshot.overdue_invoices}
            alert={snapshot.overdue_invoices > 0}
            note={
              snapshot.overdue_invoices > 0
                ? "The dunning ladder is on it"
                : "Nothing overdue"
            }
          />
        </div>
      </Section>
      <Section title="Subscriptions by status">
        <BarList data={snapshot.subscription_counts} />
      </Section>
    </>
  );
}
