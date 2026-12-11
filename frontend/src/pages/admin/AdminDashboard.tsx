import { useEffect, useState } from "react";

import { analyticsApi } from "../../api/endpoints";
import type {
  AnalyticsSnapshot,
  ArAgingReport,
  OverdueInvoice,
} from "../../api/types";
import {
  BarList,
  ErrorNote,
  Section,
  Skeleton,
  StatCard,
} from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";
import { saveBlob } from "../../lib/download";

const CURRENCIES = [
  "INR",
  "USD",
  "EUR",
  "GBP",
  "JPY",
  "AUD",
  "CAD",
  "CHF",
  "NZD",
  "SGD",
  "AED",
];

type AgingBucketKey =
  | "current"
  | "1_30_days"
  | "31_60_days"
  | "61_90_days"
  | "90_plus_days";

const AGING_BUCKETS: { key: AgingBucketKey; label: string }[] = [
  { key: "current", label: "Current" },
  { key: "1_30_days", label: "1-30 days" },
  { key: "31_60_days", label: "31-60 days" },
  { key: "61_90_days", label: "61-90 days" },
  { key: "90_plus_days", label: "90+ days" },
];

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
  const [aging, setAging] = useState<ArAgingReport | null>(null);
  const [overdue, setOverdue] = useState<OverdueInvoice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Reporting filters (Sprint 2): explicit window and optional currency.
  const [currency, setCurrency] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const [nextSnapshot, nextAging, nextOverdue] = await Promise.all([
          analyticsApi.snapshot({
            currency: currency === "" ? undefined : currency,
            start_date:
              startDate === "" ? undefined : `${startDate}T00:00:00Z`,
            end_date: endDate === "" ? undefined : `${endDate}T23:59:59Z`,
          }),
          analyticsApi.arAging(currency === "" ? undefined : currency),
          analyticsApi.overdue(currency === "" ? undefined : currency),
        ]);
        if (cancelled) return;
        setSnapshot(nextSnapshot);
        setAging(nextAging);
        setOverdue(nextOverdue);
        setError(null);
      } catch (err) {
        if (!cancelled) setError(String((err as Error).message));
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [currency, startDate, endDate]);

  async function downloadOverdueCsv() {
    setError(null);
    try {
      const { filename, text } = await analyticsApi.overdueCsv(
        currency === "" ? undefined : currency,
      );
      saveBlob(
        filename ?? "overdue-invoices.csv",
        new Blob([text], { type: "text/csv;charset=utf-8" }),
      );
    } catch (err) {
      setError(String((err as Error).message));
    }
  }

  if (error !== null && snapshot === null) return <ErrorNote message={error} />;
  if (snapshot === null || aging === null || overdue === null) {
    return <Skeleton rows={4} />;
  }

  return (
    <>
      <Section title="Finance snapshot">
        <p className="muted">
          As of {new Date(snapshot.as_of).toLocaleString("en-IN")}. Reporting
          window {formatDate(snapshot.window.start_date)} –{" "}
          {formatDate(snapshot.window.end_date)}. All figures come from
          committed records; nothing is estimated.
        </p>
        <div className="inline-form" role="group" aria-label="Reporting filters">
          <label htmlFor="analytics-currency">Currency</label>
          <select
            id="analytics-currency"
            value={currency}
            onChange={(event) => setCurrency(event.target.value)}
          >
            <option value="">All currencies</option>
            {CURRENCIES.map((code) => (
              <option key={code} value={code}>
                {code}
              </option>
            ))}
          </select>
          <label htmlFor="analytics-start">Start date</label>
          <input
            id="analytics-start"
            type="date"
            value={startDate}
            onChange={(event) => setStartDate(event.target.value)}
          />
          <label htmlFor="analytics-end">End date</label>
          <input
            id="analytics-end"
            type="date"
            value={endDate}
            onChange={(event) => setEndDate(event.target.value)}
          />
        </div>
        <ErrorNote message={error} />
        <div className="stat-grid">
          <StatCard
            label="MRR (monthly recurring revenue)"
            value={amountsText(snapshot.mrr_by_currency)}
          />
          <StatCard
            label="Revenue collected this window"
            value={amountsText(snapshot.revenue_this_month_by_currency)}
          />
          <StatCard
            label="Refunds this window"
            value={amountsText(snapshot.refunds_this_month_by_currency)}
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

      <Section title="Accounts receivable ageing">
        <p className="muted">
          Open invoice balances bucketed by days past due. Paid and void
          invoices are excluded; balances not yet due sit in Current.
        </p>
        <table>
          <thead>
            <tr>
              <th>Currency</th>
              {AGING_BUCKETS.map((bucket) => (
                <th key={bucket.key}>{bucket.label}</th>
              ))}
              <th>Total</th>
              <th>Invoices</th>
            </tr>
          </thead>
          <tbody>
            {aging.by_currency.map((entry) => (
              <tr key={entry.currency}>
                <td>
                  <code>{entry.currency}</code>
                </td>
                {AGING_BUCKETS.map((bucket) => (
                  <td key={bucket.key}>
                    {formatMoney(
                      entry[bucket.key].amount_minor,
                      entry.currency,
                    )}
                    <div className="muted">
                      {entry[bucket.key].invoice_count} invoice(s)
                    </div>
                  </td>
                ))}
                <td>
                  <strong>{formatMoney(entry.total_minor, entry.currency)}</strong>
                </td>
                <td>{entry.invoice_count}</td>
              </tr>
            ))}
            {aging.by_currency.length === 0 && (
              <tr>
                <td colSpan={AGING_BUCKETS.length + 3} className="muted">
                  No open receivables.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Section>

      <Section title="Overdue worklist">
        <p className="muted">
          Every open invoice past its due date, newest exposure first. Export
          the same rows as CSV for a collections hand-off.
        </p>
        <button type="button" onClick={() => void downloadOverdueCsv()}>
          Download CSV
        </button>
        <table>
          <thead>
            <tr>
              <th>Invoice</th>
              <th>Customer</th>
              <th>Currency</th>
              <th>Remaining</th>
              <th>Due</th>
              <th>Days overdue</th>
            </tr>
          </thead>
          <tbody>
            {overdue.map((row) => (
              <tr key={row.invoice_id}>
                <td>
                  <code>{row.number}</code>
                </td>
                <td>{row.customer_name ?? row.customer_email ?? "-"}</td>
                <td>{row.currency}</td>
                <td>{formatMoney(row.remaining_minor, row.currency)}</td>
                <td>{formatDate(row.due_date)}</td>
                <td>{row.days_overdue}</td>
              </tr>
            ))}
            {overdue.length === 0 && (
              <tr>
                <td colSpan={6} className="muted">
                  Nothing overdue.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Section>
    </>
  );
}
