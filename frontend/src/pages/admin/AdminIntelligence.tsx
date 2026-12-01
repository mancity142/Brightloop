import { useEffect, useState, type FormEvent } from "react";

import { intelligenceApi } from "../../api/endpoints";
import type {
  AnomalyReport,
  CopilotAnswer,
  ForecastReport,
} from "../../api/types";
import {
  EmptyState,
  ErrorNote,
  Section,
  Skeleton,
  StatCard,
  StatusBadge,
} from "../../components/ui";
import { formatDate, titleCase } from "../../lib/format";
import { amountsText, describeError, formatRate } from "../../lib/intelligence";

export function AdminIntelligence() {
  const [anomalies, setAnomalies] = useState<AnomalyReport | null>(null);
  const [forecast, setForecast] = useState<ForecastReport | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<CopilotAnswer | null>(null);
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([intelligenceApi.anomalies(), intelligenceApi.forecast()])
      .then(([anomalyReport, forecastReport]) => {
        if (cancelled) return;
        setAnomalies(anomalyReport);
        setForecast(forecastReport);
      })
      .catch((error: unknown) => {
        if (!cancelled) setLoadError(describeError(error));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function ask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = question.trim();
    if (trimmed === "" || asking) return;
    setAsking(true);
    setAskError(null);
    setAnswer(null);
    try {
      setAnswer(await intelligenceApi.ask(trimmed));
    } catch (error) {
      setAskError(describeError(error));
    } finally {
      setAsking(false);
    }
  }

  if (loadError !== null) return <ErrorNote message={loadError} />;
  if (anomalies === null || forecast === null) return <Skeleton rows={5} />;

  const recoveryEntries = Object.entries(forecast.dunning_recovery_rates);

  return (
    <>
      <Section title="Anomaly flags">
        <p className="muted">
          Last {anomalies.lookback_days} days · {anomalies.total} flag(s) as of{" "}
          {formatDate(anomalies.as_of)}.
        </p>
        {anomalies.flags.length === 0 ? (
          <EmptyState
            title="No anomalies detected"
            hint="Invoice spikes, duplicate charges and refund anomalies will appear here."
          />
        ) : (
          <ul className="flag-list">
            {anomalies.flags.map((flag, index) => (
              <li key={`${flag.kind}-${flag.subject}-${index}`}>
                <div>
                  <StatusBadge value={flag.severity} />{" "}
                  <strong>{titleCase(flag.kind)}</strong>{" "}
                  <span className="muted">{flag.subject}</span>
                </div>
                <div>{flag.detail}</div>
                <div className="muted">
                  Observed {flag.observed} · expected {flag.expected}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Revenue forecast">
        <p className="muted">
          Current MRR: {amountsText(forecast.current_mrr_by_currency)} · as of{" "}
          {formatDate(forecast.as_of)}.
        </p>
        <div className="stat-grid">
          {forecast.horizons.map((horizon) => (
            <StatCard
              key={horizon.days}
              label={`${horizon.days}-day MRR`}
              value={amountsText(horizon.projected_mrr_by_currency)}
              note={`Drops ${amountsText(
                horizon.scheduled_drops_by_currency,
              )} · recovery ${amountsText(
                horizon.expected_recovery_by_currency,
              )}`}
            />
          ))}
        </div>
        <p className="muted">{forecast.basis.method}</p>
        <p className="muted">
          Basis: {forecast.basis.billable_subscriptions} billable
          subscription(s), {forecast.basis.scheduled_cancellations} scheduled
          cancellation(s), {forecast.basis.past_due_invoices} past-due
          invoice(s).
        </p>
        {recoveryEntries.length > 0 && (
          <p className="muted">
            Historical dunning recovery:{" "}
            {recoveryEntries
              .map(([step, rate]) => `step ${step} ${formatRate(rate)}`)
              .join(" · ")}
          </p>
        )}
      </Section>

      <Section title="Billing Copilot">
        <p className="muted">
          Read-only: answers are built from committed billing rows and the
          copilot cannot change any record.
        </p>
        <form onSubmit={ask}>
          <label htmlFor="copilot-question">Question</label>
          <textarea
            id="copilot-question"
            aria-label="Billing question"
            rows={3}
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
          />
          <button type="submit" disabled={asking || question.trim() === ""}>
            {asking ? "Asking…" : "Ask copilot"}
          </button>
        </form>
        <ErrorNote message={askError} />
        {answer !== null && (
          <div className="copilot-answer">
            <p>{answer.answer}</p>
            <p className="muted">
              Provider {answer.provider}
              {answer.tool_calls.length > 0 &&
                ` · tools: ${answer.tool_calls
                  .map((call) => call.tool)
                  .join(", ")}`}
            </p>
          </div>
        )}
      </Section>
    </>
  );
}
