import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import type {
  AnomalyReport,
  ChurnRiskReport,
  CopilotAnswer,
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
  })),
  current_mrr_by_currency: [{ currency: "INR", amount_minor: 99_900 }],
  dunning_recovery_rates: { "1": 0.5 },
  basis: {
    billable_subscriptions: 1,
    scheduled_cancellations: 0,
    past_due_invoices: 0,
    recovery_window_days: 30,
    method: "Mechanical projection from committed rows.",
  },
};

const ANSWER: CopilotAnswer = {
  answer: "MRR is healthy.",
  provider: "deterministic",
  tool_calls: [{ tool: "forecast", arguments: {}, result: {} }],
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

function stubApi() {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/anomalies")) return jsonResponse(ANOMALIES);
      if (url.endsWith("/admin/forecast")) return jsonResponse(FORECAST);
      if (url.endsWith("/admin/churn-risk")) return jsonResponse(CHURN);
      if (url.endsWith("/admin/copilot/ask")) return jsonResponse(ANSWER);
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

  it("shows an empty state when nothing is flagged", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/admin/anomalies")) {
          return jsonResponse({ ...ANOMALIES, flags: [], counts: {}, total: 0 });
        }
        if (url.endsWith("/admin/churn-risk")) return jsonResponse(CHURN);
        return jsonResponse(FORECAST);
      }),
    );
    render(<AdminIntelligence />);

    expect(await screen.findByText("No anomalies detected")).toBeTruthy();
  });
});
