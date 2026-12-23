import { useCallback, useEffect, useState } from "react";

import { intelligenceApi } from "../../api/endpoints";
import type {
  ChurnEvaluationRun,
  ChurnModelArtifact,
  ChurnModelStatus,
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
import { describeError } from "../../lib/intelligence";

function percent(value: number | null, digits = 1): string {
  if (value === null) return "n/a";
  return `${(value * 100).toFixed(digits)}%`;
}

function numericMetric(
  metrics: Record<string, unknown>,
  key: string,
): number | null {
  const value = metrics[key];
  return typeof value === "number" ? value : null;
}

function effectiveDecision(run: ChurnEvaluationRun): string {
  if (run.effective_decision !== null && run.effective_decision !== undefined) {
    return run.effective_decision;
  }
  if (run.review !== null) return run.review.decision;
  return "unreviewed";
}

export function AdminChurnModel({
  canReview = true,
}: {
  canReview?: boolean;
} = {}) {
  const [status, setStatus] = useState<ChurnModelStatus | null>(null);
  const [artifacts, setArtifacts] = useState<ChurnModelArtifact[] | null>(null);
  const [runs, setRuns] = useState<ChurnEvaluationRun[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const reload = useCallback(async () => {
    const [modelStatus, modelRows, runRows] = await Promise.all([
      intelligenceApi.churnModelStatus(),
      intelligenceApi.churnModels(),
      intelligenceApi.churnEvaluationRuns(),
    ]);
    setStatus(modelStatus);
    setArtifacts(modelRows);
    setRuns(runRows);
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      intelligenceApi.churnModelStatus(),
      intelligenceApi.churnModels(),
      intelligenceApi.churnEvaluationRuns(),
    ])
      .then(([modelStatus, modelRows, runRows]) => {
        if (cancelled) return;
        setStatus(modelStatus);
        setArtifacts(modelRows);
        setRuns(runRows);
      })
      .catch((error: unknown) => {
        if (!cancelled) setLoadError(describeError(error));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function runAction(key: string, action: () => Promise<string>) {
    if (busy !== null) return;
    setBusy(key);
    setActionError(null);
    setNotice(null);
    try {
      const message = await action();
      await reload();
      setNotice(message);
    } catch (error) {
      setActionError(describeError(error));
    } finally {
      setBusy(null);
    }
  }

  if (loadError !== null) return <ErrorNote message={loadError} />;
  if (status === null || artifacts === null || runs === null) {
    return <Skeleton rows={5} />;
  }

  const active = status.model;
  const drift = status.drift;
  const artifactsByRun = new Map(
    artifacts.map((artifact) => [artifact.run_id, artifact]),
  );

  const activeMetrics = active?.metrics ?? {};
  const activeImprovement = numericMetric(
    activeMetrics,
    "precision_at_k_improvement",
  );
  const activeModelPrecision = numericMetric(activeMetrics, "precision_at_k");
  const activeRulePrecision = numericMetric(
    activeMetrics,
    "baseline_precision_at_k",
  );
  const calibration = drift?.calibration ?? null;
  const shiftedFeatures =
    drift?.feature_drift.filter((feature) => feature.shifted) ?? [];

  return (
    <>
      <Section title="Serving model">
        <p className="muted">
          The deterministic rule score stays primary. An active artifact adds
          an advisory probability beside it; activation and rollback are
          admin-only and require an effective promote review on the source run.
        </p>
        {!status.active || active === null || drift === null ? (
          <EmptyState
            title="Rule-only scoring"
            hint="Promote a sufficient evaluation run, then activate it below to serve an advisory model probability."
          />
        ) : (
          <>
            <div className="stat-grid">
              <StatCard
                label="Active version"
                value={active.version}
                note={`Activated ${formatDate(active.activated_at)}`}
              />
              <StatCard
                label="Monitoring status"
                value={titleCase(drift.status)}
                note={`${drift.predictions} logged prediction(s) in the last ${drift.window_days} day(s)`}
              />
              <StatCard
                label="Score PSI"
                value={drift.psi === null ? "n/a" : drift.psi.toFixed(3)}
                note={titleCase(drift.psi_level)}
              />
              <StatCard
                label="Calibration gap"
                value={
                  calibration?.calibration_gap === null ||
                  calibration?.calibration_gap === undefined
                    ? "n/a"
                    : calibration.calibration_gap.toFixed(3)
                }
                note={`${calibration?.matured_predictions ?? 0} matured of ${calibration?.min_matured ?? 0} required`}
              />
            </div>
            <p className="muted">
              Algorithm {active.algorithm} · train window{" "}
              {formatDate(active.train_window_start)} to{" "}
              {formatDate(active.train_window_end)} · test window{" "}
              {formatDate(active.test_window_start)} to{" "}
              {formatDate(active.test_window_end)} · horizon{" "}
              {active.horizon_days ?? "n/a"} day(s).
            </p>
            <p className="muted">
              At promotion: rule precision@k {percent(activeRulePrecision)} vs
              model {percent(activeModelPrecision)} · improvement{" "}
              {percent(activeImprovement)}.
            </p>
            <p className="muted">
              Drift: {titleCase(drift.status)} · PSI threshold 0.10 monitor /
              0.25 drift · predicted probability mean{" "}
              {drift.predicted_probability_mean === null
                ? "n/a"
                : drift.predicted_probability_mean.toFixed(3)}{" "}
              · training churn rate {percent(drift.train_churn_rate)}.
              {shiftedFeatures.length > 0
                ? ` Shifted features: ${shiftedFeatures
                    .map((feature) => feature.feature)
                    .join(", ")}.`
                : " No feature shift beyond 1.0 standard deviation."}
            </p>
            {drift.drift_detected && (
              <p className="error-text">
                Drift detected. Review the monitoring evidence and decide
                whether to retrain, roll back or deactivate. Drift never
                changes a score by itself.
              </p>
            )}
            <p className="muted">{drift.note}</p>
            {canReview && (
              <div>
                <button
                  type="button"
                  onClick={() =>
                    runAction("deactivate", async () => {
                      const result =
                        await intelligenceApi.deactivateChurnModel();
                      return result.deactivated
                        ? `Deactivated ${result.version ?? "the active model"}. Scoring is rule-only.`
                        : "No model was active.";
                    })
                  }
                  disabled={busy !== null}
                >
                  {busy === "deactivate"
                    ? "Deactivating..."
                    : "Deactivate active model"}
                </button>
              </div>
            )}
          </>
        )}
        <ErrorNote message={actionError} />
        {notice !== null && <p className="muted">{notice}</p>}
      </Section>

      <Section title="Model version history">
        <p className="muted">
          Artifacts are immutable. Reactivating an earlier artifact is the
          rollback path: it deactivates the current model in the same
          transaction and is refused if the source run was later held or
          rejected.
        </p>
        {artifacts.length === 0 ? (
          <EmptyState
            title="No model versions"
            hint="Activate a promotion-ready run to create the first artifact."
          />
        ) : (
          <ul className="flag-list">
            {artifacts.map((artifact) => (
              <li key={artifact.id}>
                <div>
                  <StatusBadge value={artifact.active ? "active" : "inactive"} />{" "}
                  <strong>{artifact.version}</strong>{" "}
                  <span className="muted">
                    run {artifact.run_id.slice(0, 8)} · created{" "}
                    {formatDate(artifact.created_at)}
                    {artifact.deactivated_at !== null
                      ? ` · deactivated ${formatDate(artifact.deactivated_at)}`
                      : ""}
                  </span>
                </div>
                <div className="muted">
                  {artifact.features.length} feature(s) · precision@k{" "}
                  {percent(numericMetric(artifact.metrics, "precision_at_k"))} ·
                  rule baseline{" "}
                  {percent(
                    numericMetric(artifact.metrics, "baseline_precision_at_k"),
                  )}{" "}
                  · train {artifact.train_window_start ?? "n/a"} to{" "}
                  {artifact.train_window_end ?? "n/a"}
                </div>
                {canReview && !artifact.active && (
                  <div>
                    <button
                      type="button"
                      onClick={() =>
                        runAction(`reactivate-${artifact.id}`, async () => {
                          await intelligenceApi.reactivateChurnModel(artifact.id);
                          return `Rolled back to ${artifact.version}.`;
                        })
                      }
                      disabled={busy !== null}
                    >
                      {busy === `reactivate-${artifact.id}`
                        ? "Reactivating..."
                        : `Reactivate ${artifact.version}`}
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Evaluation runs">
        <p className="muted">
          A run can be activated only when it is sufficient, recommended the
          model over the rule and carries an effective promote review. Review
          decisions are recorded on the Intelligence page.
        </p>
        {runs.length === 0 ? (
          <EmptyState
            title="No evaluation runs"
            hint="Persist a run from the Intelligence page to start the review trail."
          />
        ) : (
          <ul className="flag-list">
            {runs.map((run) => {
              const decision = effectiveDecision(run);
              const existing = artifactsByRun.get(run.id);
              const gateOpen =
                !run.insufficient_data && run.promotion_recommended;
              const canActivate =
                canReview && gateOpen && decision === "promote" && !existing;
              return (
                <li key={run.id}>
                  <div>
                    <StatusBadge value={decision} />{" "}
                    <strong>{formatDate(run.created_at)}</strong>{" "}
                    <span className="muted">
                      run {run.id.slice(0, 8)} · rule{" "}
                      {percent(run.baseline_precision_at_k)} vs model{" "}
                      {percent(run.model_precision_at_k)} · improvement{" "}
                      {percent(run.precision_at_k_improvement)}
                    </span>
                  </div>
                  <div className="muted">
                    {run.insufficient_data
                      ? `Insufficient data: ${run.reasons.join(" ")}`
                      : run.promotion_recommended
                        ? "Promotion recommended"
                        : "Promotion not recommended"}{" "}
                    · {run.train_samples} train / {run.test_samples} test
                    samples · served {run.served ? "yes" : "no"}
                    {existing !== undefined
                      ? ` · artifact ${existing.version}`
                      : ""}
                  </div>
                  {canActivate && (
                    <div>
                      <button
                        type="button"
                        onClick={() =>
                          runAction(`activate-run-${run.id}`, async () => {
                            const artifact =
                              await intelligenceApi.activateChurnEvaluationRun(
                                run.id,
                              );
                            return `Activated ${artifact.version} for advisory serving.`;
                          })
                        }
                        disabled={busy !== null}
                      >
                        {busy === `activate-run-${run.id}`
                          ? "Activating..."
                          : "Activate as advisory model"}
                      </button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Section>
    </>
  );
}
