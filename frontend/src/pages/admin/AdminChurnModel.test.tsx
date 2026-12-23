import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import type {
  ChurnEvaluationRun,
  ChurnModelArtifact,
  ChurnModelDrift,
  ChurnModelStatus,
  ChurnPromotionReview,
} from "../../api/types";
import { AdminChurnModel } from "./AdminChurnModel";

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

const REVIEW: ChurnPromotionReview = {
  id: "review-1",
  decision: "promote",
  note: "Backtested lift",
  reviewer_email: "admin@example.com",
  created_at: "2026-12-01T00:00:00+00:00",
  kind: "review",
};

function artifact(
  id: string,
  version: string,
  runId: string,
  active: boolean,
): ChurnModelArtifact {
  return {
    id,
    version,
    run_id: runId,
    algorithm: "logistic_regression_sgd",
    features: [
      "score",
      "scheduled_cancellation_points",
      "overdue_invoice_points",
      "failed_payment_points",
      "usage_drop_points",
    ],
    coefficients: { score: -0.5 },
    means: [20, 0, 0, 0, 0],
    stds: [10, 1, 1, 1, 1],
    weights: [-0.5, 0, 0, 0, 0],
    bias: 0.1,
    train_churn_rate: 0.4,
    train_window_start: "2026-08-01",
    train_window_end: "2026-09-30",
    test_window_start: "2026-10-01",
    test_window_end: "2026-10-31",
    horizon_days: 30,
    score_bin_edges: [10, 20, 30, 40],
    score_bin_reference: [0.2, 0.2, 0.2, 0.2, 0.2],
    metrics: {
      precision_at_k: 0.8,
      baseline_precision_at_k: 0.6,
      precision_at_k_improvement: 0.2,
      k: 5,
    },
    active,
    created_at: "2026-12-01T00:00:00+00:00",
    activated_at: "2026-12-01T00:05:00+00:00",
    deactivated_at: active ? null : "2026-12-02T00:05:00+00:00",
  };
}

const DRIFT: ChurnModelDrift = {
  as_of: "2026-12-22T12:00:00+00:00",
  model_version: "churn-logreg-20261201-bbbbbbbb",
  window_days: 30,
  window_start: "2026-11-23",
  window_end: "2026-12-22",
  predictions: 42,
  min_predictions: 10,
  psi: 0.08,
  psi_level: "stable",
  predicted_probability_mean: 0.27,
  train_churn_rate: 0.4,
  feature_drift: [
    {
      feature: "score",
      reference_mean: 20,
      reference_std: 10,
      current_mean: 21,
      delta_std: 0.1,
      shifted: false,
    },
  ],
  calibration: {
    horizon_days: 30,
    matured_predictions: 20,
    min_matured: 20,
    actual_churn_rate: 0.3,
    mean_predicted_probability: 0.27,
    calibration_gap: 0.03,
    brier_score: 0.18,
  },
  drift_detected: false,
  status: "stable",
  method: "PSI on score bins, standardized feature shift and calibration gap.",
  note: "Drift is advisory telemetry and never changes a score by itself.",
};

function run(
  id: string,
  created: string,
  decision: "promote" | "hold" | "reject" | null,
): ChurnEvaluationRun {
  return {
    id,
    as_of: created,
    train_days: 90,
    test_days: 30,
    horizon_days: 30,
    train_window_start: "2026-08-01",
    train_window_end: "2026-09-30",
    test_window_start: "2026-10-01",
    test_window_end: "2026-10-31",
    train_samples: 40,
    test_samples: 10,
    train_churned: 16,
    test_churned: 4,
    insufficient_data: false,
    reasons: [],
    k: 5,
    baseline_precision_at_k: 0.6,
    model_precision_at_k: 0.8,
    precision_at_k_improvement: 0.2,
    promotion_recommended: true,
    served: false,
    coverage: {
      expected_days: 120,
      snapshot_days: 110,
      coverage_ratio: 0.92,
      customer_days_expected: 480,
      customer_days_present: 440,
      customer_coverage_ratio: 0.92,
      customers: 40,
      latest_snapshot_date: "2026-10-31",
      warning: false,
    },
    drift: {
      score_mean_train: 20,
      score_mean_test: 21,
      score_mean_delta: 1,
      score_mean_p_value: 0.5,
      score_mean_p_adjusted: 0.5,
      churn_rate_train: 0.4,
      churn_rate_test: 0.4,
      churn_rate_delta: 0,
      churn_rate_p_value: 1,
      churn_rate_p_adjusted: 1,
      p_value_adjustment: "holm",
      max_tier_share_delta: 0.05,
      drift_detected: false,
      method: "Holm-adjusted tests",
      warning: null,
    },
    created_by_email: "admin@example.com",
    created_at: created,
    review: decision === null ? null : { ...REVIEW, decision },
    review_history: decision === null ? [] : [{ ...REVIEW, decision }],
    effective_decision: decision,
  };
}

function stubLifecycleApi() {
  let activeId: string | null = "art-2";
  let thirdArtifact: ChurnModelArtifact | null = null;
  const runs = [
    run("run-1", "2026-12-01T00:00:00+00:00", "promote"),
    run("run-2", "2026-12-02T00:00:00+00:00", "promote"),
    run("run-3", "2026-12-03T00:00:00+00:00", "promote"),
  ];
  const baseArtifacts = [
    artifact(
      "art-1",
      "churn-logreg-20261201-aaaaaaaa",
      "run-1",
      false,
    ),
    artifact(
      "art-2",
      "churn-logreg-20261202-bbbbbbbb",
      "run-2",
      false,
    ),
  ];
  const allArtifacts = () => [
    ...(thirdArtifact === null ? [] : [thirdArtifact]),
    ...baseArtifacts,
  ];
  const withActiveFlags = () =>
    allArtifacts().map((row) => ({ ...row, active: row.id === activeId }));
  const status = (): ChurnModelStatus => {
    const rows = withActiveFlags();
    const active = rows.find((row) => row.active) ?? null;
    return {
      active: active !== null,
      model: active,
      drift:
        active === null
          ? null
          : { ...DRIFT, model_version: active.version },
    };
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const path = url.pathname;
    const method = init?.method ?? "GET";
    if (method === "GET" && path.endsWith("/admin/churn-risk/model")) {
      return jsonResponse(status());
    }
    if (method === "GET" && path.endsWith("/admin/churn-risk/models")) {
      return jsonResponse(withActiveFlags());
    }
    if (method === "GET" && path.endsWith("/admin/churn-risk/evaluation/runs")) {
      return jsonResponse(runs);
    }
    if (method === "POST" && path.endsWith("/admin/churn-risk/model/deactivate")) {
      const current = withActiveFlags().find((row) => row.active) ?? null;
      activeId = null;
      return jsonResponse({
        deactivated: current !== null,
        version: current?.version ?? null,
      });
    }
    if (method === "POST" && path.endsWith("/models/art-1/activate")) {
      activeId = "art-1";
      const row = withActiveFlags().find((item) => item.id === "art-1");
      return jsonResponse(row);
    }
    if (
      method === "POST" &&
      path.endsWith("/evaluation/runs/run-3/activate")
    ) {
      thirdArtifact = artifact(
        "art-3",
        "churn-logreg-20261203-cccccccc",
        "run-3",
        true,
      );
      activeId = "art-3";
      return jsonResponse(thirdArtifact);
    }
    throw new Error(`Unexpected request: ${method} ${url.pathname}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AdminChurnModel", () => {
  it("shows the active model, drift and lifecycle history, and supports deactivate, rollback and activate", async () => {
    stubLifecycleApi();
    render(<AdminChurnModel />);

    expect(
      await screen.findAllByText("churn-logreg-20261202-bbbbbbbb"),
    ).toHaveLength(2);
    expect(screen.getAllByText("Stable").length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Rule-only scoring")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Deactivate active model" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", {
        name: "Reactivate churn-logreg-20261201-aaaaaaaa",
      }),
    ).toBeTruthy();
    const activateRun = screen.getByRole("button", {
      name: "Activate as advisory model",
    });
    expect(activateRun).toBeTruthy();

    fireEvent.click(
      screen.getByRole("button", { name: "Deactivate active model" }),
    );
    expect(await screen.findByText("Rule-only scoring")).toBeTruthy();
    expect(
      await screen.findByText(
        "Deactivated churn-logreg-20261202-bbbbbbbb. Scoring is rule-only.",
      ),
    ).toBeTruthy();

    fireEvent.click(
      screen.getByRole("button", {
        name: "Reactivate churn-logreg-20261201-aaaaaaaa",
      }),
    );
    expect(
      await screen.findByText("Rolled back to churn-logreg-20261201-aaaaaaaa."),
    ).toBeTruthy();
    expect(
      (await screen.findAllByText("churn-logreg-20261201-aaaaaaaa")).length,
    ).toBeGreaterThanOrEqual(2);

    fireEvent.click(
      screen.getByRole("button", { name: "Activate as advisory model" }),
    );
    expect(
      await screen.findByText(
        "Activated churn-logreg-20261203-cccccccc for advisory serving.",
      ),
    ).toBeTruthy();
    await waitFor(() => {
      expect(
        screen.getAllByText("churn-logreg-20261203-cccccccc").length,
      ).toBeGreaterThanOrEqual(2);
    });
  });

  it("hides lifecycle mutation controls from staff", async () => {
    stubLifecycleApi();
    render(<AdminChurnModel canReview={false} />);

    expect(
      await screen.findAllByText("churn-logreg-20261202-bbbbbbbb"),
    ).toHaveLength(2);
    expect(
      screen.queryByRole("button", { name: "Deactivate active model" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", {
        name: "Reactivate churn-logreg-20261201-aaaaaaaa",
      }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Activate as advisory model" }),
    ).toBeNull();
  });
});
