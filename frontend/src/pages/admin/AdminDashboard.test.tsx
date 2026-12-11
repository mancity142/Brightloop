import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import type {
  AnalyticsSnapshot,
  ArAgingReport,
  MarginReport,
  OverdueInvoice,
} from "../../api/types";
import { AdminDashboard } from "./AdminDashboard";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SNAPSHOT: AnalyticsSnapshot = {
  as_of: "2026-12-09T00:00:00+00:00",
  window: {
    start_date: "2026-11-09T00:00:00+00:00",
    end_date: "2026-12-09T00:00:00+00:00",
  },
  subscription_counts: { active: 3, past_due: 1 },
  mrr_by_currency: [{ currency: "INR", amount_minor: 99900 }],
  revenue_this_month_by_currency: [{ currency: "INR", amount_minor: 147500 }],
  refunds_this_month_by_currency: [],
  open_receivables_by_currency: [{ currency: "INR", amount_minor: 147500 }],
  overdue_invoices: 1,
};

const AGING: ArAgingReport = {
  as_of: "2026-12-09T00:00:00+00:00",
  buckets: [
    "current",
    "1_30_days",
    "31_60_days",
    "61_90_days",
    "90_plus_days",
  ],
  by_currency: [
    {
      currency: "INR",
      current: { amount_minor: 0, invoice_count: 0 },
      "1_30_days": { amount_minor: 0, invoice_count: 0 },
      "31_60_days": { amount_minor: 147500, invoice_count: 1 },
      "61_90_days": { amount_minor: 0, invoice_count: 0 },
      "90_plus_days": { amount_minor: 0, invoice_count: 0 },
      total_minor: 147500,
      invoice_count: 1,
    },
  ],
};

const OVERDUE: OverdueInvoice[] = [
  {
    invoice_id: "inv-1",
    number: "INV-000001",
    customer_id: "customer-1",
    customer_email: "customer@example.com",
    customer_name: "Customer",
    currency: "INR",
    remaining_minor: 147500,
    due_date: "2026-11-27T00:00:00+00:00",
    issued_at: "2026-11-01T00:00:00+00:00",
    days_overdue: 12,
  },
];

const MARGINS: MarginReport = {
  as_of: "2026-12-09T00:00:00+00:00",
  basis:
    "Recurring subscription book normalized to monthly; current product cost price; tax and metered usage excluded.",
  by_currency: [
    {
      currency: "INR",
      subscription_count: 1,
      quantity: 2,
      revenue_minor: 20000,
      cost_minor: 8000,
      margin_minor: 12000,
      margin_bps: 6000,
      products: [
        {
          product_id: "product-1",
          product_name: "Suite",
          subscription_count: 1,
          quantity: 2,
          revenue_minor: 20000,
          cost_minor: 8000,
          margin_minor: 12000,
          margin_bps: 6000,
        },
      ],
    },
  ],
};

function stubApi() {
  return vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/admin/analytics/ar-aging")) return jsonResponse(AGING);
    if (url.includes("/admin/analytics/overdue.csv")) {
      return new Response("number,currency\nINV-000001,INR\n", {
        status: 200,
        headers: {
          "Content-Type": "text/csv",
          "Content-Disposition": 'attachment; filename="overdue.csv"',
        },
      });
    }
    if (url.includes("/admin/analytics/overdue")) return jsonResponse(OVERDUE);
    if (url.includes("/admin/analytics/margins")) return jsonResponse(MARGINS);
    if (url.includes("/admin/analytics")) return jsonResponse(SNAPSHOT);
    return jsonResponse({}, 404);
  });
}

function findCall(
  fetchMock: ReturnType<typeof stubApi>,
  predicate: (url: string) => boolean,
) {
  return vi.waitFor(() => {
    const call = fetchMock.mock.calls.find(([input]) =>
      predicate(String(input)),
    );
    expect(call).toBeTruthy();
    return call;
  });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("AdminDashboard Sprint 2 reporting", () => {
  it("renders the ageing table and the overdue worklist", async () => {
    vi.stubGlobal("fetch", stubApi());
    render(<AdminDashboard />);

    expect(await screen.findByText("INV-000001")).toBeTruthy();
    expect(screen.getByText("31-60 days")).toBeTruthy();
    expect(screen.getAllByText(/₹1,475\.00/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Customer").length).toBeGreaterThan(0);
    expect(screen.getByText("12")).toBeTruthy();
  });

  it("renders product margins from the cost-price report", async () => {
    vi.stubGlobal("fetch", stubApi());
    render(<AdminDashboard />);

    expect(await screen.findByText("Product margins")).toBeTruthy();
    expect(screen.getByText("Suite")).toBeTruthy();
    expect(screen.getAllByText("₹120.00").length).toBeGreaterThan(0);
    expect(screen.getByText("60%")).toBeTruthy();
  });

  it("requests every report with the selected currency", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminDashboard />);
    await screen.findByText("INV-000001");

    fireEvent.change(screen.getByLabelText("Currency"), {
      target: { value: "USD" },
    });

    await findCall(
      fetchMock,
      (url) => url.includes("/admin/analytics") && url.includes("currency=USD"),
    );
    await findCall(fetchMock, (url) =>
      url.includes("/admin/analytics/overdue") && url.includes("currency=USD"),
    );
    await findCall(fetchMock, (url) =>
      url.includes("/admin/analytics/margins") && url.includes("currency=USD"),
    );
  });

  it("downloads the overdue worklist as CSV", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: vi.fn(() => "blob:mock"),
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: vi.fn(),
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<AdminDashboard />);
    await screen.findByText("INV-000001");

    fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));

    await findCall(fetchMock, (url) =>
      url.endsWith("/admin/analytics/overdue.csv"),
    );
  });
});
