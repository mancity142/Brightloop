import { useEffect, useState, type FormEvent } from "react";

import { intelligenceApi } from "../../api/endpoints";
import type {
  AnomalyReport,
  ChurnEvaluation,
  ChurnEvaluationRun,
  ChurnPromotionDecision,
  ChurnRiskReport,
  CopilotActionProposal,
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

function pValue(value: number | null): string {
  if (value === null) return "n/a";
  return value < 0.001 ? "<0.001" : value.toFixed(3);
}

export function AdminIntelligence({
  canReview = true,
}: {
  canReview?: boolean;
} = {}) {
  const [anomalies, setAnomalies] = useState<AnomalyReport | null>(null);
  const [forecast, setForecast] = useState<ForecastReport | null>(null);
  const [churn, setChurn] = useState<ChurnRiskReport | null>(null);
  const [evaluation, setEvaluation] = useState<ChurnEvaluation | null>(null);
  const [runs, setRuns] = useState<ChurnEvaluationRun[]>([]);
  const [runBusy, setRunBusy] = useState<string | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [reviewNote, setReviewNote] = useState("");
  const [recovery, setRecovery] = useState<DeclineRecoveryReport | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<CopilotAnswer | null>(null);
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState<string | null>(null);

  const [actions, setActions] = useState<CopilotActionProposal[]>([]);
  const [actionSubscription, setActionSubscription] = useState("");
  const [actionKind, setActionKind] = useState<
    CopilotActionProposal["action"]
  >("pause_subscription");
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      intelligenceApi.anomalies(),
      intelligenceApi.forecast(),
      intelligenceApi.churnRisk(),
      intelligenceApi.churnEvaluation(),
      intelligenceApi.churnEvaluationRuns(),
      intelligenceApi.declineRecovery(),
      intelligenceApi.listActions(),
    ])
      .then(
        ([
          anomalyReport,
          forecastReport,
          churnReport,
          evaluationReport,
          runRows,
          recoveryReport,
          actionRows,
        ]) => {
          if (cancelled) return;
          setAnomalies(anomalyReport);
          setForecast(forecastReport);
          setChurn(churnReport);
          setEvaluation(evaluationReport);
          setRuns(runRows);
          setRecovery(recoveryReport);
          setActions(actionRows);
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

  async function proposeAction(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const subscriptionId = actionSubscription.trim();
    if (subscriptionId === "" || actionBusy !== null) return;
    setActionBusy("propose");
    setActionError(null);
    try {
      const created = await intelligenceApi.proposeAction(
        actionKind,
        subscriptionId,
      );
      setActions((rows) => [created, ...rows]);
      setActionSubscription("");
    } catch (error) {
      setActionError(describeError(error));
    } finally {
      setActionBusy(null);
    }
  }

  async function decideAction(
    proposalId: string,
    decision: "confirm" | "cancel",
  ) {
    if (actionBusy !== null) return;
    setActionBusy(proposalId);
    setActionError(null);
    try {
      const updated =
        decision === "confirm"
          ? await intelligenceApi.confirmAction(proposalId)
          : await intelligenceApi.cancelAction(proposalId);
      setActions((rows) =>
        rows.map((row) => (row.id === proposalId ? updated : row)),
      );
    } catch (error) {
      setActionError(describeError(error));
    } finally {
      setActionBusy(null);
    }
  }

  async function persistRun() {
    if (runBusy !== null) return;
    setRunBusy("persist");
    setRunError(null);
    try {
      const created = await intelligenceApi.persistChurnEvaluation();
      setRuns((rows) => [created, ...rows]);
    } catch (error) {
      setRunError(describeError(error));
    } finally {
      setRunBusy(null);
    }
  }

  async function reviewRun(runId: string, decision: ChurnPromotionDecision) {
    if (runBusy !== null) return;
    setRunBusy(runId);
    setRunError(null);
    try {
      const updated = await intelligenceApi.reviewChurnEvaluationRun(
        runId,
        decision,
        reviewNote.trim() === "" ? null : reviewNote.trim(),
      );
      setRuns((rows) => rows.map((row) => (row.id === runId ? updated : row)));
      setReviewNote("");
    } catch (error) {
      setRunError(describeError(error));
    } finally {
      setRunBusy(null);
    }
  }

  async function amendRun(runId: string, decision: ChurnPromotionDecision) {
    if (runBusy !== null) return;
    setRunBusy(runId);
    setRunError(null);
    try {
      const updated = await intelligenceApi.amendChurnEvaluationRunReview(
        runId,
        decision,
        reviewNote.trim() === "" ? null : reviewNote.trim(),
      );
      setRuns((rows) => rows.map((row) => (row.id === runId ? updated : row)));
      setReviewNote("");
    } catch (error) {
      setRunError(describeError(error));
    } finally {
      setRunBusy(null);
    }
  }

  if (loadError !== null) return <ErrorNote message={loadError} />;
  if (
    anomalies === null ||
    forecast === null ||
    churn === null ||
    evaluation === null ||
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

      <Section title="Churn model evaluation">
        <p className="muted">
          Time split: {evaluation.train_samples} train snapshot(s) (
          {formatDate(evaluation.train_window_start)} –{" "}
          {formatDate(evaluation.train_window_end)}) and{" "}
          {evaluation.test_samples} test snapshot(s) (
          {formatDate(evaluation.test_window_start)} –{" "}
          {formatDate(evaluation.test_window_end)}), labelled{" "}
          {evaluation.horizon_days} days later.
        </p>
        {evaluation.insufficient_data ? (
          <p className="muted">
            Withheld: {evaluation.reasons.join(" ")}
          </p>
        ) : (
          <>
            <div className="stat-grid">
              <StatCard
                label={`Rule precision@${evaluation.k}`}
                value={formatRate(evaluation.baseline.precision_at_k ?? 0)}
                note={`${evaluation.baseline.churned_in_top_k ?? 0} of top ${
                  evaluation.k
                } churned`}
              />
              <StatCard
                label={`Model precision@${evaluation.k}`}
                value={formatRate(evaluation.model.precision_at_k ?? 0)}
                note={`${evaluation.model.churned_in_top_k ?? 0} of top ${
                  evaluation.k
                } churned`}
              />
            </div>
            <p className="muted">
              Improvement{" "}
              {formatRate(evaluation.precision_at_k_improvement ?? 0)} ·{" "}
              {evaluation.promotion_recommended
                ? "model beat the rule on this split"
                : "rule held"}
              . Served: no.
            </p>
          </>
        )}
        <p className="muted">{evaluation.note}</p>
        <div className="stat-grid">
          <StatCard
            label="Day coverage"
            value={formatRate(evaluation.coverage.coverage_ratio)}
            note={`${evaluation.coverage.snapshot_days} of ${evaluation.coverage.expected_days} day(s) with a snapshot`}
          />
          <StatCard
            label="Customer coverage"
            value={
              evaluation.coverage.customer_coverage_ratio === null
                ? "n/a"
                : formatRate(evaluation.coverage.customer_coverage_ratio)
            }
            note={
              evaluation.coverage.customer_days_present === null ||
              evaluation.coverage.customer_days_expected === null
                ? "Not measured in this run (pre-Phase 71)."
                : `${evaluation.coverage.customer_days_present} of ${evaluation.coverage.customer_days_expected} expected customer-day(s) · ${evaluation.coverage.customers} customer(s)`
            }
          />
          <StatCard
            label="Train/test drift"
            value={evaluation.drift.drift_detected ? "Detected" : "None"}
            note={`Score mean ${evaluation.drift.score_mean_train ?? "—"} → ${
              evaluation.drift.score_mean_test ?? "—"
            } · churn rate ${formatRate(
              evaluation.drift.churn_rate_train ?? 0,
            )} → ${formatRate(evaluation.drift.churn_rate_test ?? 0)}`}
          />
        </div>
        <p className="muted">
          Drift tests: churn-rate p={pValue(evaluation.drift.churn_rate_p_value)}{" "}
          (adjusted {pValue(evaluation.drift.churn_rate_p_adjusted)}) · score-mean
          p={pValue(evaluation.drift.score_mean_p_value)} (adjusted{" "}
          {pValue(evaluation.drift.score_mean_p_adjusted)}) ·{" "}
          {evaluation.drift.p_value_adjustment === "holm"
            ? "Holm-adjusted"
            : "no adjustment"}{" "}
          · {evaluation.drift.method ?? "Method not recorded in this run."}
        </p>
        {evaluation.coverage.warning && (
          <p className="muted">
            Coverage warning: {evaluation.coverage.snapshot_days} snapshot
            day(s)
            {evaluation.coverage.customer_days_present !== null &&
            evaluation.coverage.customer_days_expected !== null
              ? ` and ${evaluation.coverage.customer_days_present} of ${evaluation.coverage.customer_days_expected} expected customer-day(s)`
              : ""}{" "}
            across the requested window.
          </p>
        )}
        {evaluation.drift.warning !== null && (
          <p className="muted">Drift warning: {evaluation.drift.warning}</p>
        )}
        <div>
          <button type="button" onClick={persistRun} disabled={runBusy !== null}>
            {runBusy === "persist"
              ? "Persisting…"
              : "Persist evaluation run"}
          </button>
        </div>
        <ErrorNote message={runError} />
        <h3>Recent evaluation runs</h3>
        {runs.length === 0 ? (
          <EmptyState
            title="No stored runs"
            hint="Persist the current evaluation to keep an immutable report for review."
          />
        ) : (
          <>
            {canReview && (
              <>
                <label htmlFor="review-note">Review note (optional)</label>
                <input
                  id="review-note"
                  aria-label="Review note"
                  value={reviewNote}
                  onChange={(event) => setReviewNote(event.target.value)}
                  maxLength={1000}
                />
              </>
            )}
            <ul className="flag-list">
              {runs.map((run) => {
                const gateOpen =
                  !run.insufficient_data && run.promotion_recommended;
                const history =
                  (run.review_history ?? []).length > 0
                    ? run.review_history
                    : run.review !== null
                      ? [{ ...run.review, kind: "review" as const }]
                      : [];
                const effective =
                  history.length > 0 ? history[history.length - 1] : null;
                return (
                  <li key={run.id}>
                    <div>
                      <strong>{formatDate(run.created_at)}</strong>{" "}
                      <span className="muted">
                        {run.train_samples} train / {run.test_samples} test ·
                        rule {formatRate(run.baseline_precision_at_k ?? 0)} vs
                        model {formatRate(run.model_precision_at_k ?? 0)}
                      </span>
                    </div>
                    <div className="muted">
                      {run.promotion_recommended
                        ? "Promotion recommended"
                        : "Promotion not recommended"}{" "}
                      · served: {run.served ? "yes" : "no"} · customer
                      coverage{" "}
                      {run.coverage.customer_coverage_ratio === null
                        ? "n/a"
                        : formatRate(run.coverage.customer_coverage_ratio)}
                      {run.coverage.warning ? " (warning)" : ""}
                      {run.drift.drift_detected ? " · drift detected" : ""}
                    </div>
                    {effective !== null ? (
                      <div>
                        <StatusBadge value={effective.decision} />{" "}
                        <span className="muted">
                          effective decision by{" "}
                          {effective.reviewer_email ?? "unknown"}
                          {effective.note !== null
                            ? ` · ${effective.note}`
                            : ""}
                          {history.length > 1
                            ? ` · ${history.length - 1} amendment(s)`
                            : ""}
                        </span>
                        {history.length > 1 && (
                          <ul className="muted">
                            {history.map((entry) => (
                              <li key={entry.id}>
                                {entry.kind === "amendment"
                                  ? "Amended"
                                  : "Reviewed"}{" "}
                                to {titleCase(entry.decision)} by{" "}
                                {entry.reviewer_email ?? "unknown"} on{" "}
                                {formatDate(entry.created_at)}
                                {entry.note !== null
                                  ? ` · ${entry.note}`
                                  : ""}
                              </li>
                            ))}
                          </ul>
                        )}
                        {canReview && (
                          <div>
                            <button
                              type="button"
                              onClick={() => amendRun(run.id, "promote")}
                              disabled={runBusy !== null || !gateOpen}
                              title={
                                gateOpen
                                  ? undefined
                                  : "Only a sufficient run that beat the rule can be promoted."
                              }
                            >
                              Amend to promote
                            </button>{" "}
                            <button
                              type="button"
                              onClick={() => amendRun(run.id, "hold")}
                              disabled={runBusy !== null}
                            >
                              Amend to hold
                            </button>{" "}
                            <button
                              type="button"
                              onClick={() => amendRun(run.id, "reject")}
                              disabled={runBusy !== null}
                            >
                              Amend to reject
                            </button>
                          </div>
                        )}
                      </div>
                    ) : canReview ? (
                      <div>
                        <button
                          type="button"
                          onClick={() => reviewRun(run.id, "promote")}
                          disabled={runBusy !== null || !gateOpen}
                          title={
                            gateOpen
                              ? undefined
                              : "Only a sufficient run that beat the rule can be promoted."
                          }
                        >
                          Promote
                        </button>{" "}
                        <button
                          type="button"
                          onClick={() => reviewRun(run.id, "hold")}
                          disabled={runBusy !== null}
                        >
                          Hold
                        </button>{" "}
                        <button
                          type="button"
                          onClick={() => reviewRun(run.id, "reject")}
                          disabled={runBusy !== null}
                        >
                          Reject
                        </button>
                      </div>
                    ) : (
                      <div className="muted">
                        Awaiting an admin decision.
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          </>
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

      <Section title="Action proposals">
        <p className="muted">
          Proposing is inert. A staff member must confirm before the existing
          service changes anything; the decision is recorded here and the
          change is audited. Proposals expire after 15 minutes.
        </p>
        <form onSubmit={proposeAction}>
          <label htmlFor="action-subscription">Subscription id</label>
          <input
            id="action-subscription"
            aria-label="Subscription id"
            value={actionSubscription}
            onChange={(event) => setActionSubscription(event.target.value)}
            placeholder="UUID"
          />
          <label htmlFor="action-kind">Action</label>
          <select
            id="action-kind"
            aria-label="Action"
            value={actionKind}
            onChange={(event) =>
              setActionKind(
                event.target.value as CopilotActionProposal["action"],
              )
            }
          >
            <option value="pause_subscription">Pause</option>
            <option value="resume_subscription">Resume</option>
          </select>
          <button
            type="submit"
            disabled={
              actionBusy !== null || actionSubscription.trim() === ""
            }
          >
            {actionBusy === "propose" ? "Proposing…" : "Propose"}
          </button>
        </form>
        <ErrorNote message={actionError} />
        {actions.length === 0 ? (
          <EmptyState
            title="No action proposals"
            hint="Propose a pause or resume above; nothing happens until someone confirms it."
          />
        ) : (
          <ul className="flag-list">
            {actions.map((row) => (
              <li key={row.id}>
                <div>
                  <StatusBadge value={row.status} />{" "}
                  <strong>
                    {row.action === "pause_subscription"
                      ? "Pause subscription"
                      : "Resume subscription"}
                  </strong>
                </div>
                <div>{row.summary}</div>
                <div className="muted">
                  Proposed by {row.proposed_by_email ?? "unknown"} ·{" "}
                  {formatDate(row.proposed_at)}
                  {row.decided_by_email !== null &&
                    ` · decided by ${row.decided_by_email}`}
                </div>
                {row.status === "proposed" && (
                  <div>
                    <button
                      type="button"
                      onClick={() => decideAction(row.id, "confirm")}
                      disabled={actionBusy !== null}
                    >
                      Confirm
                    </button>{" "}
                    <button
                      type="button"
                      onClick={() => decideAction(row.id, "cancel")}
                      disabled={actionBusy !== null}
                    >
                      Cancel
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>
    </>
  );
}
