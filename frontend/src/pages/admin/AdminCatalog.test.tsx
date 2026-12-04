import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import type { Plan, Price, Product, TaxRate, UsagePrice } from "../../api/types";
import { AdminCatalog } from "./AdminCatalog";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const PRODUCT: Product = {
  id: "product-1",
  name: "Suite",
  description: null,
  is_archived: false,
};

const PLAN: Plan = {
  id: "plan-1",
  product_id: "product-1",
  name: "Pro",
  description: null,
  status: "active",
  interval_unit: "month",
  interval_count: 1,
  trial_days: 0,
};

const PRICE: Price = {
  id: "price-1",
  plan_id: "plan-1",
  currency: "INR",
  unit_amount_minor: 99900,
  is_archived: false,
};

const USAGE_PRICE: UsagePrice = {
  id: "usage-1",
  plan_id: "plan-1",
  currency: "INR",
  metric_key: "api.calls",
  unit_amount_minor: 10,
  included_quantity: 100,
  archived_at: null,
  created_at: "2026-12-01T00:00:00+00:00",
};

const TAX: TaxRate = {
  id: "tax-1",
  name: "GST",
  basis_points: 1800,
  jurisdiction: null,
  is_default: true,
  is_active: true,
};

function stubApi(usagePrices: UsagePrice[] = [USAGE_PRICE]) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/products?")) return jsonResponse([PRODUCT]);
    if (url.endsWith("/products/product-1/plans")) return jsonResponse([PLAN]);
    if (url.endsWith("/plans/plan-1/usage-prices")) {
      if (init?.method === "POST") {
        return jsonResponse(
          { ...USAGE_PRICE, id: "usage-2", metric_key: "events.processed" },
          201,
        );
      }
      return jsonResponse(usagePrices);
    }
    if (url.endsWith("/plans/plan-1/prices")) return jsonResponse([PRICE]);
    if (url.endsWith("/usage-prices/usage-1/archive")) {
      return jsonResponse({
        ...USAGE_PRICE,
        archived_at: "2026-12-04T00:00:00+00:00",
      });
    }
    if (url.endsWith("/taxes")) return jsonResponse([TAX]);
    return jsonResponse({}, 404);
  });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("AdminCatalog usage prices", () => {
  it("shows a metered price with its allowance", async () => {
    vi.stubGlobal("fetch", stubApi());
    render(<AdminCatalog />);

    expect(await screen.findByText(/api\.calls:/)).toBeTruthy();
    expect(screen.getByText(/\(100 free\)/)).toBeTruthy();
  });

  it("creates a metered price for the selected plan", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminCatalog />);
    await screen.findByText(/api\.calls:/);

    fireEvent.change(screen.getByLabelText("Plan"), {
      target: { value: "plan-1" },
    });
    fireEvent.change(screen.getByLabelText("Metric key"), {
      target: { value: "events.processed" },
    });
    fireEvent.change(screen.getByLabelText("Unit amount (minor)"), {
      target: { value: "25" },
    });
    fireEvent.change(screen.getByLabelText("Included per period"), {
      target: { value: "50" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Add metered price" }),
    );

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([input, init]) =>
          String(input).endsWith("/plans/plan-1/usage-prices") &&
          (init as RequestInit | undefined)?.method === "POST",
      );
      expect(call).toBeTruthy();
      return call;
    });
    expect((post?.[1] as RequestInit).body).toBe(
      JSON.stringify({
        currency: "INR",
        metric_key: "events.processed",
        unit_amount_minor: 25,
        included_quantity: 50,
      }),
    );
    expect(await screen.findByText(/events\.processed:/)).toBeTruthy();
  });

  it("archives a metered price", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminCatalog />);
    await screen.findByText(/api\.calls:/);

    fireEvent.click(screen.getByRole("button", { name: "Archive" }));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(([input]) =>
        String(input).endsWith("/usage-prices/usage-1/archive"),
      );
      expect(call).toBeTruthy();
      return call;
    });
    expect((post?.[1] as RequestInit).method).toBe("POST");
  });
});
