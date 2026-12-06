import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import type {
  AnomalyReport,
  ChurnEvaluation,
  ChurnEvaluationRun,
  ChurnRiskReport,
  CopilotActionProposal,
  CopilotAnswer,
  DeclineRecoveryReport,
  ForecastReport,
} from "../../api/types";
import { AdminIntelligence } from "./AdminIntelligence";

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

const ANOMALIES: AnomalyReport = {
  as_of: "2026-12-01T00:00:00+00:00",
  lookback_days: 30,
  flags: [
    {
      kind: "duplicate_charge",
      severity: "high",
      subject: "inv-1",
      observed: 2,
      expected: 1,
      detail: "2 identical payments on one invoice.",
    },
  ],
  counts: { duplicate_charge: 1 },
  total: 1,
};

const FORECAST: ForecastReport = {
  as_of: "2026-12-01T00:00:00+00:00",
  horizons: [30, 60, 90].map((days) => ({
    days,
    projected_mrr_by_currency: [{ currency: "INR", amount_minor: 99_900 }],
    scheduled_drops_by_currency: [],
    expected_recovery_by_currency: [],
    run_rate_scenario_by_currency: null,
  })),
  current_mrr_by_currency: [{ currency: "INR", amount_minor: 99_900 }],
  dunning_recovery_rates: { "1": 0.5 },
  plan_change_activity: {
    first_change_at: null,
    coverage_days: 0,
    lookback_days: 90,
    changes_in_window: 0,
    windows: [
      {
        days: 30,
        upgrades: 0,
        downgrades: 0,
        lateral: 0,
        net_mrr_delta_by_currency: [],
      },
      {
        days: 90,
        upgrades: 0,
        downgrades: 0,
        lateral: 0,
        net_mrr_delta_by_currency: [],
      },
    ],
    run_rate: {
      available: false,
      reason: "Only 0 day(s) of plan-change history; need 90.",
      observed_days: 0,
      monthly_net_delta_by_currency: [],
      assumption: "Repeats the net plan-change delta once per month.",
    },
  },
  basis: {
    billable_subscriptions: 1,
    scheduled_cancellations: 0,
    past_due_invoices: 0,
    recovery_window_days: 30,
    plan_change_history: {
      lookback_days: 90,
      changes_in_window: 0,
      run_rate_available: false,
    },
    method: "Mechanical projection from committed rows.",
  },
};

const ANSWER: CopilotAnswer = {
  answer: "MRR is healthy.",
  provider: "deterministic",
  tool_calls: [{ tool: "forecast", arguments: {}, result: {} }],
};

const PROPOSAL: CopilotActionProposal = {
  id: "proposal-1",
  action: "pause_subscription",
  arguments: { subscription_id: "sub-1" },
  summary:
    "Pause subscription sub-1 for customer@example.com (Pro); active -> paused.",
  status: "proposed",
  proposed_by_id: "staff-1",
  proposed_by_email: "staff@example.com",
  proposed_at: "2026-12-01T00:00:00+00:00",
  expires_at: "2026-12-01T00:15:00+00:00",
  decided_by_id: null,
  decided_by_email: null,
  decided_at: null,
  result: null,
};

const CHURN: ChurnRiskReport = {
  as_of: "2026-12-01T00:00:00+00:00",
  scored_customers: 1,
  counts: { low: 0, watch: 0, at_risk: 1, critical: 0 },
  risks: [
    {
      customer_id: "cust-1",
      customer_email: "customer@example.com",
      score: 55,
      tier: "at_risk",
      factors: [
        {
          code: "scheduled_cancellation",
          label: "Scheduled cancellation",
          points: 55,
          detail: "1 live subscription scheduled to cancel at period end.",
        },
      ],
      action: "Confirm the cancellation date and ask for the reason.",
    },
  ],
};

const CHURN_EVALUATION: ChurnEvaluation = {
  as_of: "2026-12-01T00:00:00+00:00",
  horizon_days: 30,
  train_days: 90,
  test_days: 30,
  train_window_start: "2026-08-01",
  train_window_end: "2026-09-30",
  test_window_start: "2026-10-01",
  test_window_end: "2026-10-31",
  train_samples: 40,
  test_samples: 10,
  train_churned: 20,
  test_churned: 5,
  insufficient_data: false,
  reasons: [],
  k: 1,
  baseline: { precision_at_k: 0, churned_in_top_k: 0 },
  model: { precision_at_k: 1, churned_in_top_k: 1 },
  model_details: {
    coefficients: { score: -0.5 },
    intercept: 0.1,
    train_churn_rate: 0.5,
    features: ["score"],
  },
  precision_at_k_improvement: 1,
  promotion_recommended: true,
  served: false,
  coverage: {
    expected_days: 121,
    snapshot_days: 100,
    coverage_ratio: 0.83,
    customer_days_expected: 120,
    customer_days_present: 100,
    customer_coverage_ratio: 0.83,
    customers: 40,
    latest_snapshot_date: "2026-10-31",
    warning: false,
  },
  drift: {
    score_mean_train: 30,
    score_mean_test: 32,
    score_mean_delta: 2,
    score_mean_p_value: 0.4,
    score_mean_p_adjusted: 0.4,
    churn_rate_train: 0.5,
    churn_rate_test: 0.5,
    churn_rate_delta: 0,
    churn_rate_p_value: 1.0,
    churn_rate_p_adjusted: 1.0,
    p_value_adjustment: "holm",
    max_tier_share_delta: 0.1,
    drift_detected: false,
    method:
      "Two-sided Fisher exact test on the churn-rate table and Welch's t-test on the mean score; p-values are Holm-Bonferroni adjusted for the two comparisons.",
    warning: null,
  },
  note: "Evaluation only; the model is never persisted or served.",
};

const CHURN_RUN: ChurnEvaluationRun = {
  id: "run-1",
  as_of: "2026-12-01T00:00:00+00:00",
  train_days: 90,
  test_days: 30,
  horizon_days: 30,
  train_window_start: "2026-08-01",
  train_window_end: "2026-09-30",
  test_window_start: "2026-10-01",
  test_window_end: "2026-10-31",
  train_samples: 40,
  test_samples: 10,
  train_churned: 20,
  test_churned: 5,
  insufficient_data: false,
  reasons: [],
  k: 1,
  baseline_precision_at_k: 0,
  model_precision_at_k: 1,
  precision_at_k_improvement: 1,
  promotion_recommended: true,
  served: false,
  coverage: CHURN_EVALUATION.coverage,
  drift: CHURN_EVALUATION.drift,
  created_by_email: "staff@example.com",
  created_at: "2026-12-01T00:00:00+00:00",
  review: null,
  review_history: [],
  effective_decision: null,
};

const REVIEWED_RUN: ChurnEvaluationRun = {
  ...CHURN_RUN,
  review: {
    id: "review-1",
    decision: "hold",
    note: "Initial call.",
    reviewer_email: "admin@example.com",
    created_at: "2026-12-01T00:05:00+00:00",
    kind: "review",
  },
  review_history: [
    {
      id: "review-1",
      decision: "hold",
      note: "Initial call.",
      reviewer_email: "admin@example.com",
      created_at: "2026-12-01T00:05:00+00:00",
      kind: "review",
    },
  ],
  effective_decision: "hold",
};

const EMPTY_STATS = {
  declines: 0,
  recovered: 0,
  recovery_rate: 0,
  median_days_to_recovery: null,
};

const RECOVERY: DeclineRecoveryReport = {
  as_of: "2026-12-01T00:00:00+00:00",
  window_days: 30,
  recovery_window_days: 30,
  policy_version: "2026-12-dunning-1",
  totals: {
    declines: 1,
    recovered: 1,
    recovery_rate: 1,
    median_days_to_recovery: 2,
  },
  by_class: [
    {
      decline_class: "soft",
      label: "Temporary decline",
      retryable: true,
      next_retry_days: 2,
      recommended_action:
        "Retry in 2 days; if it fails again, ask for a different payment method.",
      declines: 1,
      recovered: 1,
      recovery_rate: 1,
      median_days_to_recovery: 2,
    },
  ],
  by_code: [
    {
      code: "insufficient_funds",
      decline_class: "soft",
      declines: 1,
      recovered: 1,
      recovery_rate: 1,
      median_days_to_recovery: 2,
    },
  ],
  dunning_observed: {
    after_attempt: { ...EMPTY_STATS, declines: 1, recovered: 1, recovery_rate: 1 },
    no_attempt: EMPTY_STATS,
  },
  policies: [
    {
      decline_class: "soft",
      label: "Temporary decline",
      retryable: true,
      next_retry_days: 2,
      recommended_action:
        "Retry in 2 days; if it fails again, ask for a different payment method.",
      customer_guidance: "Your last payment was declined for a temporary reason.",
    },
  ],
  note: "Event-level and observational; not causal.",
};

function stubApi(
  forecast: ForecastReport = FORECAST,
  runs: ChurnEvaluationRun[] = [CHURN_RUN],
) {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/admin/anomalies")) return jsonResponse(ANOMALIES);
      if (url.endsWith("/admin/forecast")) return jsonResponse(forecast);
      if (url.endsWith("/admin/churn-risk/evaluation/runs")) {
        return jsonResponse(
          method === "POST" ? { ...CHURN_RUN, id: "run-2" } : runs,
        );
      }
      if (url.endsWith("/review/amendments")) {
        const body = JSON.parse(String(init?.body));
        const review = {
          id: "review-1",
          decision: "hold",
          note: null,
          reviewer_email: "admin@example.com",
          created_at: "2026-12-01T00:05:00+00:00",
          kind: "review" as const,
        };
        const amendment = {
          id: "amendment-1",
          decision: body.decision,
          note: body.note,
          reviewer_email: "admin@example.com",
          created_at: "2026-12-01T00:10:00+00:00",
          kind: "amendment" as const,
        };
        return jsonResponse({
          ...CHURN_RUN,
          review,
          review_history: [review, amendment],
          effective_decision: body.decision,
        });
      }
      if (url.endsWith("/review")) {
        const body = JSON.parse(String(init?.body));
        const review = {
          id: "review-1",
          decision: body.decision,
          note: body.note,
          reviewer_email: "admin@example.com",
          created_at: "2026-12-01T00:05:00+00:00",
          kind: "review" as const,
        };
        return jsonResponse({
          ...CHURN_RUN,
          review,
          review_history: [review],
          effective_decision: body.decision,
        });
      }
      if (url.endsWith("/admin/churn-risk/evaluation")) {
        return jsonResponse(CHURN_EVALUATION);
      }
      if (url.endsWith("/admin/churn-risk")) return jsonResponse(CHURN);
      if (url.endsWith("/admin/payments/decline-recovery")) {
        return jsonResponse(RECOVERY);
      }
      if (url.endsWith("/admin/copilot/ask")) return jsonResponse(ANSWER);
      if (url.endsWith("/admin/copilot/actions")) {
        return jsonResponse([PROPOSAL]);
      }
      if (url.endsWith("/admin/copilot/actions/propose")) {
        return jsonResponse(PROPOSAL);
      }
      if (url.endsWith("/confirm")) {
        return jsonResponse({
          ...PROPOSAL,
          status: "confirmed",
          decided_by_id: "staff-1",
          decided_by_email: "staff@example.com",
          decided_at: "2026-12-01T00:05:00+00:00",
          result: { status: "paused" },
        });
      }
      if (url.endsWith("/cancel")) {
        return jsonResponse({
          ...PROPOSAL,
          status: "cancelled",
          decided_by_id: "staff-1",
          decided_by_email: "staff@example.com",
          decided_at: "2026-12-01T00:05:00+00:00",
        });
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AdminIntelligence", () => {
  it("renders anomaly flags and the 30/60/90-day forecast", async () => {
    stubApi();
    render(<AdminIntelligence />);

    expect(await screen.findByText("Duplicate Charge")).toBeTruthy();
    expect(
      screen.getByText("2 identical payments on one invoice."),
    ).toBeTruthy();
    expect(screen.getByText("30-day MRR")).toBeTruthy();
    expect(screen.getByText("60-day MRR")).toBeTruthy();
    expect(screen.getByText("90-day MRR")).toBeTruthy();
    // No plan-change history: activity is shown as zero, the run-rate
    // scenario is explicitly withheld with its reason.
    expect(screen.getByText(/Plan changes \(last 30 days\)/)).toBeTruthy();
    expect(
      screen.getByText(
        /Run-rate scenario withheld: Only 0 day\(s\) of plan-change history/,
      ),
    ).toBeTruthy();
  });

  it("shows plan-change activity and the gated run-rate scenario", async () => {
    stubApi({
      ...FORECAST,
      horizons: FORECAST.horizons.map((horizon) => ({
        ...horizon,
        run_rate_scenario_by_currency: [
          { currency: "INR", amount_minor: 103_900 },
        ],
      })),
      plan_change_activity: {
        first_change_at: "2026-09-01T00:00:00+00:00",
        coverage_days: 90,
        lookback_days: 90,
        changes_in_window: 10,
        windows: [
          {
            days: 30,
            upgrades: 2,
            downgrades: 1,
            lateral: 0,
            net_mrr_delta_by_currency: [{ currency: "INR", amount_minor: 4_000 }],
          },
          {
            days: 90,
            upgrades: 6,
            downgrades: 4,
            lateral: 0,
            net_mrr_delta_by_currency: [{ currency: "INR", amount_minor: 4_000 }],
          },
        ],
        run_rate: {
          available: true,
          reason: null,
          observed_days: 90,
          monthly_net_delta_by_currency: [
            { currency: "INR", amount_minor: 1_333 },
          ],
          assumption: "Repeats the net plan-change delta once per month.",
        },
      },
      basis: {
        ...FORECAST.basis,
        plan_change_history: {
          lookback_days: 90,
          changes_in_window: 10,
          run_rate_available: true,
        },
      },
    });
    render(<AdminIntelligence />);

    expect(
      await screen.findByText(/2 upgrade\(s\), 1 downgrade\(s\), 0 lateral/),
    ).toBeTruthy();
    expect(screen.getByText(/Run-rate scenario \(30 days\):/)).toBeTruthy();
    expect(
      screen.getByText(/Repeats the net plan-change delta once per month/),
    ).toBeTruthy();
  });

  it("shows churn risk with its score, reason and suggested action", async () => {
    stubApi();
    render(<AdminIntelligence />);

    expect(await screen.findByText("customer@example.com")).toBeTruthy();
    expect(screen.getByText("score 55")).toBeTruthy();
    expect(screen.getByText("Scheduled cancellation +55")).toBeTruthy();
    expect(
      screen.getByText("Confirm the cancellation date and ask for the reason."),
    ).toBeTruthy();
  });

  it("compares the model with the rule on a time split", async () => {
    stubApi();
    render(<AdminIntelligence />);

    expect(
      await screen.findByText(/Time split: 40 train snapshot/),
    ).toBeTruthy();
    expect(screen.getByText("Rule precision@1")).toBeTruthy();
    expect(screen.getByText("Model precision@1")).toBeTruthy();
    expect(screen.getByText(/model beat the rule on this split/)).toBeTruthy();
    expect(screen.getByText(/Served: no/)).toBeTruthy();
  });

  it("shows day and customer coverage plus drift tests", async () => {
    stubApi();
    render(<AdminIntelligence />);

    expect(await screen.findByText("Day coverage")).toBeTruthy();
    expect(screen.getByText("Customer coverage")).toBeTruthy();
    expect(screen.getByText("Train/test drift")).toBeTruthy();
    expect(screen.getByText(/100 of 121 day\(s\)/)).toBeTruthy();
    expect(screen.getByText(/100 of 120 expected customer-day\(s\)/)).toBeTruthy();
    expect(screen.getByText(/Score mean 30 → 32/)).toBeTruthy();
    expect(screen.getByText(/churn-rate p=1.000/)).toBeTruthy();
  });

  it("persists the current evaluation as a stored run", async () => {
    const fetchMock = stubApi();
    render(<AdminIntelligence />);
    await screen.findByText("Recent evaluation runs");

    fireEvent.click(
      screen.getByRole("button", { name: "Persist evaluation run" }),
    );

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([input, init]) =>
          String(input).endsWith("/admin/churn-risk/evaluation/runs") &&
          (init as RequestInit | undefined)?.method === "POST",
      );
      expect(call).toBeTruthy();
      return call;
    });
    expect(post).toBeTruthy();
    await vi.waitFor(() =>
      expect(screen.getAllByText(/Promotion recommended/).length).toBe(2),
    );
  });

  it("records a hold review on a stored run", async () => {
    const fetchMock = stubApi();
    render(<AdminIntelligence />);
    await screen.findByText("Recent evaluation runs");

    fireEvent.change(screen.getByLabelText("Review note"), {
      target: { value: "Need more data." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Hold" }));

    expect(await screen.findByText(/by admin@example.com/)).toBeTruthy();
    const post = fetchMock.mock.calls.find(([input]) =>
      String(input).endsWith("/evaluation/runs/run-1/review"),
    );
    expect(post).toBeTruthy();
    expect((post?.[1] as RequestInit).body).toBe(
      JSON.stringify({ decision: "hold", note: "Need more data." }),
    );
  });

  it("appends an amendment without editing the original review", async () => {
    const fetchMock = stubApi(FORECAST, [REVIEWED_RUN]);
    render(<AdminIntelligence />);
    await screen.findByText("Recent evaluation runs");

    fireEvent.change(screen.getByLabelText("Review note"), {
      target: { value: "Reconsidered." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Amend to reject" }));

    expect(
      await screen.findByText(/effective decision by admin@example.com/),
    ).toBeTruthy();
    const post = fetchMock.mock.calls.find(([input]) =>
      String(input).endsWith("/evaluation/runs/run-1/review/amendments"),
    );
    expect(post).toBeTruthy();
    expect((post?.[1] as RequestInit).body).toBe(
      JSON.stringify({ decision: "reject", note: "Reconsidered." }),
    );
  });

  it("shows decline recovery with the class policy and observed split", async () => {
    stubApi();
    render(<AdminIntelligence />);

    expect(await screen.findByText("Temporary decline")).toBeTruthy();
    expect(screen.getByText(/1\/1 recovered ·/)).toBeTruthy();
    expect(
      screen.getByText(
        "Retry in 2 days; if it fails again, ask for a different payment method.",
      ),
    ).toBeTruthy();
    expect(screen.getByText(/not causal/)).toBeTruthy();
  });

  it("asks the copilot and shows the read-only answer", async () => {
    const fetchMock = stubApi();
    render(<AdminIntelligence />);
    await screen.findByText("Duplicate Charge");

    fireEvent.change(screen.getByLabelText("Billing question"), {
      target: { value: "What is our MRR?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask copilot" }));

    expect(await screen.findByText("MRR is healthy.")).toBeTruthy();
    const post = fetchMock.mock.calls.find(([input]) =>
      String(input).endsWith("/admin/copilot/ask"),
    );
    expect(post).toBeTruthy();
    expect((post?.[1] as RequestInit).body).toBe(
      JSON.stringify({ question: "What is our MRR?" }),
    );
  });

  it("confirms a proposed action and records the decision", async () => {
    const fetchMock = stubApi();
    render(<AdminIntelligence />);
    expect(await screen.findByText(/Pause subscription sub-1/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect(await screen.findByText("Confirmed")).toBeTruthy();
    expect(screen.getByText(/decided by staff@example.com/)).toBeTruthy();
    const post = fetchMock.mock.calls.find(([input]) =>
      String(input).endsWith(
        "/admin/copilot/actions/proposal-1/confirm",
      ),
    );
    expect(post).toBeTruthy();
  });

  it("proposes a resume for a subscription id", async () => {
    const fetchMock = stubApi();
    render(<AdminIntelligence />);
    await screen.findByText(/Pause subscription sub-1/);

    fireEvent.change(screen.getByLabelText("Subscription id"), {
      target: { value: "sub-9" },
    });
    fireEvent.change(screen.getByLabelText("Action"), {
      target: { value: "resume_subscription" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Propose" }));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(([input]) =>
        String(input).endsWith("/admin/copilot/actions/propose"),
      );
      expect(call).toBeTruthy();
      return call;
    });
    expect((post?.[1] as RequestInit).body).toBe(
      JSON.stringify({
        action: "resume_subscription",
        arguments: { subscription_id: "sub-9" },
      }),
    );
  });

  it("shows an empty state when nothing is flagged", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/admin/anomalies")) {
          return jsonResponse({ ...ANOMALIES, flags: [], counts: {}, total: 0 });
        }
        if (url.endsWith("/admin/churn-risk/evaluation/runs")) {
          return jsonResponse([]);
        }
        if (url.endsWith("/admin/churn-risk/evaluation")) {
          return jsonResponse(CHURN_EVALUATION);
        }
        if (url.endsWith("/admin/churn-risk")) return jsonResponse(CHURN);
        if (url.endsWith("/admin/copilot/actions")) return jsonResponse([]);
        if (url.endsWith("/admin/payments/decline-recovery")) {
          return jsonResponse({
            ...RECOVERY,
            totals: { ...EMPTY_STATS },
            by_class: [],
          });
        }
        return jsonResponse(FORECAST);
      }),
    );
    render(<AdminIntelligence />);

    expect(await screen.findByText("No anomalies detected")).toBeTruthy();
  });
});
