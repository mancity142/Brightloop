import { useEffect, useState } from "react";

import { analyticsApi } from "../../api/endpoints";
import type {
  CohortReport,
  MrrMovementReport,
  RevenueRecognitionReport,
} from "../../api/types";
import { ErrorNote, Section, Skeleton } from "../../components/ui";
import { saveBlob } from "../../lib/download";
import {
  formatBasisPoints,
  formatDate,
  formatMoney,
} from "../../lib/format";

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

function bps(value: number | null): string {
  return value === null ? "-" : formatBasisPoints(value);
}

/** Executive SaaS analytics (Sprint 3): MRR movement waterfall with ARR and
 * retention rates, cohort retention matrix, and revenue recognition. */
export function AdminAnalytics() {
  const [movement, setMovement] = useState<MrrMovementReport | null>(null);
  const [cohorts, setCohorts] = useState<CohortReport | null>(null);
  const [recognition, setRecognition] =
    useState<RevenueRecognitionReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [currency, setCurrency] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const filters = {
          currency: currency === "" ? undefined : currency,
          start_date:
            startDate === "" ? undefined : `${startDate}T00:00:00Z`,
          end_date: endDate === "" ? undefined : `${endDate}T23:59:59Z`,
        };
        const [nextMovement, nextCohorts, nextRecognition] = await Promise.all([
          analyticsApi.mrrMovement(filters),
          analyticsApi.cohorts({
            months: 12,
            currency: currency === "" ? undefined : currency,
          }),
          analyticsApi.revenueRecognition(filters),
        ]);
        if (cancelled) return;
        setMovement(nextMovement);
        setCohorts(nextCohorts);
        setRecognition(nextRecognition);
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

  async function downloadRecognitionCsv() {
    setError(null);
    try {
      const { filename, text } = await analyticsApi.revenueRecognitionCsv({
        currency: currency === "" ? undefined : currency,
        start_date: startDate === "" ? undefined : `${startDate}T00:00:00Z`,
        end_date: endDate === "" ? undefined : `${endDate}T23:59:59Z`,
      });
      saveBlob(
        filename ?? "revenue-recognition.csv",
        new Blob([text], { type: "text/csv;charset=utf-8" }),
      );
    } catch (err) {
      setError(String((err as Error).message));
    }
  }

  if (error !== null && movement === null) return <ErrorNote message={error} />;
  if (movement === null || cohorts === null || recognition === null) {
    return <Skeleton rows={4} />;
  }

  const arrByCurrency = new Map(
    movement.arr_by_currency.map((row) => [row.currency, row.amount_minor]),
  );
  const maxMonths = cohorts.cohorts.reduce(
    (max, cohort) => Math.max(max, cohort.months.length),
    0,
  );
  const offsets = Array.from({ length: maxMonths }, (_, index) => index);

  return (
    <>
      <Section title="MRR movement">
        <p className="muted">
          As of {new Date(movement.as_of).toLocaleString("en-IN")}. Window{" "}
          {formatDate(movement.window.start_date)} –{" "}
          {formatDate(movement.window.end_date)}. ARR is ending MRR × 12; NRR
          and churn are in basis points of starting MRR (10000 = 100%).
        </p>
        <div className="inline-form" role="group" aria-label="Reporting filters">
          <label htmlFor="saas-currency">Currency</label>
          <select
            id="saas-currency"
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
          <label htmlFor="saas-start">Start date</label>
          <input
            id="saas-start"
            type="date"
            value={startDate}
            onChange={(event) => setStartDate(event.target.value)}
          />
          <label htmlFor="saas-end">End date</label>
          <input
            id="saas-end"
            type="date"
            value={endDate}
            onChange={(event) => setEndDate(event.target.value)}
          />
        </div>
        <ErrorNote message={error} />
        <table>
          <thead>
            <tr>
              <th>Currency</th>
              <th>Starting MRR</th>
              <th>New</th>
              <th>Expansion</th>
              <th>Contraction</th>
              <th>Churned</th>
              <th>Net new</th>
              <th>Ending MRR</th>
              <th>ARR</th>
              <th>NRR</th>
              <th>Logo churn</th>
              <th>Revenue churn</th>
            </tr>
          </thead>
          <tbody>
            {movement.movement_by_currency.map((row) => (
              <tr key={row.currency}>
                <td>
                  <code>{row.currency}</code>
                </td>
                <td>
                  {formatMoney(row.starting_mrr_minor, row.currency)}
                </td>
                <td>{formatMoney(row.new_mrr_minor, row.currency)}</td>
                <td>{formatMoney(row.expansion_mrr_minor, row.currency)}</td>
                <td>{formatMoney(row.contraction_mrr_minor, row.currency)}</td>
                <td>{formatMoney(row.churned_mrr_minor, row.currency)}</td>
                <td>
                  <strong>
                    {formatMoney(row.net_new_mrr_minor, row.currency)}
                  </strong>
                </td>
                <td>
                  <strong>
                    {formatMoney(row.ending_mrr_minor, row.currency)}
                  </strong>
                </td>
                <td>
                  {formatMoney(
                    arrByCurrency.get(row.currency) ?? row.ending_mrr_minor * 12,
                    row.currency,
                  )}
                </td>
                <td>{bps(row.nrr_bps)}</td>
                <td>{bps(row.logo_churn_bps)}</td>
                <td>{bps(row.revenue_churn_bps)}</td>
              </tr>
            ))}
            {movement.movement_by_currency.length === 0 && (
              <tr>
                <td colSpan={12} className="muted">
                  No subscriptions in this window.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Section>

      <Section title="Cohort retention">
        <p className="muted">
          Sign-up month cohorts by logo retention (revenue retention in
          parentheses), months 0–11.
        </p>
        <table>
          <thead>
            <tr>
              <th>Cohort</th>
              <th>Subscriptions</th>
              <th>Cohort MRR (minor)</th>
              {offsets.map((offset) => (
                <th key={offset}>M{offset}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {cohorts.cohorts.map((cohort) => {
              const byOffset = new Map(
                cohort.months.map((point) => [point.month_offset, point]),
              );
              return (
                <tr key={cohort.cohort}>
                  <td>{formatDate(cohort.cohort)}</td>
                  <td>{cohort.cohort_size}</td>
                  <td>{cohort.cohort_mrr_minor.toLocaleString("en-IN")}</td>
                  {offsets.map((offset) => {
                    const point = byOffset.get(offset);
                    if (point === undefined) {
                      return <td key={offset}>-</td>;
                    }
                    return (
                      <td key={offset}>
                        {bps(point.logo_retention_bps)}
                        <div className="muted">
                          ({bps(point.revenue_retention_bps)})
                        </div>
                      </td>
                    );
                  })}
                </tr>
              );
            })}
            {cohorts.cohorts.length === 0 && (
              <tr>
                <td colSpan={3 + offsets.length} className="muted">
                  No cohorts in the last 12 months.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Section>

      <Section title="Revenue recognition">
        <p className="muted">
          Cash collected vs. straight-line revenue recognized vs. deferred
          balance for the selected window.
        </p>
        <button type="button" onClick={() => void downloadRecognitionCsv()}>
          Download CSV
        </button>
        <table>
          <thead>
            <tr>
              <th>Currency</th>
              <th>Cash collected</th>
              <th>Recognized revenue</th>
              <th>Deferred balance</th>
            </tr>
          </thead>
          <tbody>
            {recognition.by_currency.map((row) => (
              <tr key={row.currency}>
                <td>
                  <code>{row.currency}</code>
                </td>
                <td>
                  {formatMoney(row.cash_collected_minor, row.currency)}
                </td>
                <td>{formatMoney(row.recognized_minor, row.currency)}</td>
                <td>
                  <strong>
                    {formatMoney(row.deferred_balance_minor, row.currency)}
                  </strong>
                </td>
              </tr>
            ))}
            {recognition.by_currency.length === 0 && (
              <tr>
                <td colSpan={4} className="muted">
                  No paid invoices or schedules in this window.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Section>
    </>
  );
}
