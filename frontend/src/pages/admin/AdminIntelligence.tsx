import { useEffect, useState, type FormEvent } from "react";

import { intelligenceApi } from "../../api/endpoints";
import type {
  AnomalyReport,
  ChurnRiskReport,
  CopilotAnswer,
  DeclineRecoveryReport,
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
  const [churn, setChurn] = useState<ChurnRiskReport | null>(null);
  const [recovery, setRecovery] = useState<DeclineRecoveryReport | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<CopilotAnswer | null>(null);
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      intelligenceApi.anomalies(),
      intelligenceApi.forecast(),
      intelligenceApi.churnRisk(),
      intelligenceApi.declineRecovery(),
    ])
      .then(
        ([anomalyReport, forecastReport, churnReport, recoveryReport]) => {
          if (cancelled) return;
          setAnomalies(anomalyReport);
          setForecast(forecastReport);
          setChurn(churnReport);
          setRecovery(recoveryReport);
        },
      )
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
  if (
    anomalies === null ||
    forecast === null ||
    churn === null ||
    recovery === null
  ) {
    return <Skeleton rows={5} />;
  }

  const recoveryEntries = Object.entries(forecast.dunning_recovery_rates);
  const planActivity = forecast.plan_change_activity;
  const plan30 = planActivity.windows[0];
  const runRate = planActivity.run_rate;
  const runRateAt30 = forecast.horizons[0].run_rate_scenario_by_currency;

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
        <p className="muted">
          Plan changes (last {plan30.days} days): {plan30.upgrades} upgrade(s),{" "}
          {plan30.downgrades} downgrade(s), {plan30.lateral} lateral · net{" "}
          {amountsText(plan30.net_mrr_delta_by_currency)}.
        </p>
        {runRate.available && runRateAt30 ? (
          <p className="muted">
            Run-rate scenario (30 days): {amountsText(runRateAt30)}.{" "}
            {runRate.assumption}
          </p>
        ) : (
          <p className="muted">
            Run-rate scenario withheld: {runRate.reason}
          </p>
        )}
        {recoveryEntries.length > 0 && (
          <p className="muted">
            Historical dunning recovery:{" "}
            {recoveryEntries
              .map(([step, rate]) => `step ${step} ${formatRate(rate)}`)
              .join(" · ")}
          </p>
        )}
      </Section>

      <Section title="Decline recovery">
        <p className="muted">
          Last {recovery.window_days} days · {recovery.totals.recovered} of{" "}
          {recovery.totals.declines} decline(s) recovered (
          {formatRate(recovery.totals.recovery_rate)}) · as of{" "}
          {formatDate(recovery.as_of)}.
        </p>
        {recovery.totals.declines === 0 ? (
          <EmptyState
            title="No payment declines recorded"
            hint="Declines are grouped by soft, hard and no-retry reasons as soon as a gateway reports one."
          />
        ) : (
          <ul className="flag-list">
            {recovery.by_class
              .filter((row) => row.declines > 0)
              .map((row) => (
                <li key={row.decline_class}>
                  <div>
                    <StatusBadge value={row.decline_class} />{" "}
                    <strong>{row.label}</strong>{" "}
                    <span className="muted">
                      {row.recovered}/{row.declines} recovered ·{" "}
                      {formatRate(row.recovery_rate)}
                    </span>
                  </div>
                  <div>{row.recommended_action}</div>
                  <div className="muted">
                    {row.median_days_to_recovery === null
                      ? "No recovery measured yet"
                      : `Median ${row.median_days_to_recovery} day(s) to recovery`}
                  </div>
                </li>
              ))}
          </ul>
        )}
        <p className="muted">
          Observed: {recovery.dunning_observed.after_attempt.recovered}/
          {recovery.dunning_observed.after_attempt.declines} recovered after a
          dunning notice vs {recovery.dunning_observed.no_attempt.recovered}/
          {recovery.dunning_observed.no_attempt.declines} without.{" "}
          {recovery.note}
        </p>
      </Section>

      <Section title="Churn risk">
        <p className="muted">
          {churn.scored_customers} customer(s) scored ·{" "}
          {churn.counts.critical ?? 0} critical · {churn.counts.at_risk ?? 0} at
          risk · as of {formatDate(churn.as_of)}.
        </p>
        {churn.risks.length === 0 ? (
          <EmptyState
            title="No customers at risk"
            hint="A scheduled cancellation, overdue bill, failed payment or usage drop will appear here."
          />
        ) : (
          <ul className="flag-list">
            {churn.risks.map((risk) => (
              <li key={risk.customer_id}>
                <div>
                  <StatusBadge value={risk.tier} />{" "}
                  <strong>{risk.customer_email}</strong>{" "}
                  <span className="muted">score {risk.score}</span>
                </div>
                <div>{risk.action}</div>
                <div className="muted">
                  {risk.factors.length === 0
                    ? "No signals"
                    : risk.factors
                        .map((factor) => `${factor.label} +${factor.points}`)
                        .join(" · ")}
                </div>
              </li>
            ))}
          </ul>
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
