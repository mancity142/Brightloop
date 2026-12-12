import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import type {
  Plan,
  Price,
  Product,
  ProductVariant,
  TaxRate,
  UsagePrice,
} from "../../api/types";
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
  cost_price_minor: 0,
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
  minimum_quantity: 1,
  valid_from: null,
  valid_to: null,
  auto_close_on_end: false,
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

const VARIANT: ProductVariant = {
  id: "variant-1",
  product_id: "product-1",
  name: "Odoo",
  attribute_name: "Brand",
  attribute_value: "Odoo",
  price_adjustment_minor: 2500,
  seats_per_unit: 1,
  track_inventory: false,
  stock_on_hand: 0,
  is_active: true,
};

const TRACKED_VARIANT: ProductVariant = {
  ...VARIANT,
  id: "variant-2",
  name: "Enterprise",
  seats_per_unit: 2,
  track_inventory: true,
  stock_on_hand: 4,
};

const TAX: TaxRate = {
  id: "tax-1",
  name: "GST",
  basis_points: 1800,
  jurisdiction: null,
  is_default: true,
  is_active: true,
};

function stubApi(
  usagePrices: UsagePrice[] = [USAGE_PRICE],
  variants: ProductVariant[] = [],
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/products?")) return jsonResponse([PRODUCT]);
    if (url.endsWith("/products/product-1/plans")) return jsonResponse([PLAN]);
    if (url.endsWith("/products/product-1/variants")) {
      if (init?.method === "POST") {
        return jsonResponse(VARIANT, 201);
      }
      return jsonResponse(variants);
    }
    if (url.endsWith("/variants/variant-1")) {
      return jsonResponse({ ...VARIANT, is_active: false });
    }
    if (url.endsWith("/variants/variant-1/stock")) {
      return jsonResponse({
        variant_id: "variant-1",
        track_inventory: false,
        seats_per_unit: 1,
        stock_on_hand: 0,
        reserved_seats: 0,
        available_seats: 0,
      });
    }
    if (url.endsWith("/variants/variant-2/stock")) {
      return jsonResponse({
        variant_id: "variant-2",
        track_inventory: true,
        seats_per_unit: 2,
        stock_on_hand: 4,
        reserved_seats: 1,
        available_seats: 3,
      });
    }
    if (url.includes("/variants/variant-2/stock-movements")) {
      return jsonResponse([
        {
          id: "movement-2",
          variant_id: "variant-2",
          delta: 4,
          stock_after: 4,
          reason: "initial",
          note: "Opening stock",
          created_by_id: null,
          created_at: "2026-12-01T00:00:00+00:00",
        },
      ]);
    }
    if (url.includes("/variants/variant-2/stock-adjustments")) {
      return jsonResponse({
        variant_id: "variant-2",
        track_inventory: true,
        seats_per_unit: 2,
        stock_on_hand: 6,
        reserved_seats: 1,
        available_seats: 5,
      });
    }
    if (url.includes("/variants/variant-1/stock-movements")) {
      return jsonResponse([]);
    }
    if (url.endsWith("/products/product-1")) {
      return jsonResponse({ ...PRODUCT, cost_price_minor: 2500 });
    }
    if (url.endsWith("/plans/plan-1")) {
      return jsonResponse({ ...PLAN, minimum_quantity: 5 });
    }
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

function findCall(
  fetchMock: ReturnType<typeof stubApi>,
  predicate: (url: string, init?: RequestInit) => boolean,
) {
  return vi.waitFor(() => {
    const call = fetchMock.mock.calls.find(([input, init]) =>
      predicate(String(input), init as RequestInit | undefined),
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

    fireEvent.change(screen.getByLabelText("Plan for metered price"), {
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

    const post = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/plans/plan-1/usage-prices") &&
        init?.method === "POST",
    );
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

    const post = await findCall(fetchMock, (url) =>
      url.endsWith("/usage-prices/usage-1/archive"),
    );
    expect((post?.[1] as RequestInit).method).toBe("POST");
  });
});

describe("AdminCatalog Sprint 2 sell rules", () => {
  it("saves a product cost price", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminCatalog />);
    await screen.findByText(/api\.calls:/);

    fireEvent.change(screen.getByLabelText("Cost price for Suite"), {
      target: { value: "2500" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save cost" }));

    const patch = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/products/product-1") && init?.method === "PATCH",
    );
    expect(JSON.parse(String((patch?.[1] as RequestInit).body))).toEqual({
      cost_price_minor: 2500,
    });
  });

  it("creates a product variant with a price adjustment", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminCatalog />);
    await screen.findByText(/api\.calls:/);

    fireEvent.change(screen.getByLabelText("Variant name"), {
      target: { value: "Odoo" },
    });
    fireEvent.change(screen.getByLabelText("Attribute name"), {
      target: { value: "Brand" },
    });
    fireEvent.change(screen.getByLabelText("Attribute value"), {
      target: { value: "Odoo" },
    });
    fireEvent.change(screen.getByLabelText("Price adjustment (minor)"), {
      target: { value: "2500" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add variant" }));

    const post = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/products/product-1/variants") &&
        init?.method === "POST",
    );
    expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({
      name: "Odoo",
      attribute_name: "Brand",
      attribute_value: "Odoo",
      price_adjustment_minor: 2500,
      seats_per_unit: 1,
      track_inventory: false,
      stock_on_hand: 0,
      is_active: true,
    });
    expect(await screen.findByText("Odoo")).toBeTruthy();
  });

  it("deactivates a variant", async () => {
    const fetchMock = stubApi([USAGE_PRICE], [VARIANT]);
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminCatalog />);
    await screen.findByText("Odoo");

    fireEvent.click(screen.getByRole("button", { name: "Deactivate" }));

    const patch = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/variants/variant-1") && init?.method === "PATCH",
    );
    expect(JSON.parse(String((patch?.[1] as RequestInit).body))).toEqual({
      is_active: false,
    });
  });

  it("records a stock movement and shows live availability", async () => {
    const fetchMock = stubApi([USAGE_PRICE], [VARIANT, TRACKED_VARIANT]);
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminCatalog />);
    await screen.findAllByText("Enterprise");

    // The tracked variant shows stock, reserved and available seats.
    expect(await screen.findByText("Opening stock")).toBeTruthy();
    expect(screen.getByText("untracked")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Adjust stock" }));
    fireEvent.change(screen.getByLabelText("Stock change (units)"), {
      target: { value: "2" },
    });
    fireEvent.change(screen.getByLabelText("Note"), {
      target: { value: "New batch" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Record stock movement" }),
    );

    const post = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/variants/variant-2/stock-adjustments") &&
        init?.method === "POST",
    );
    expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({
      delta: 2,
      reason: "restock",
      note: "New batch",
    });
  });

  it("saves plan sell rules", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminCatalog />);
    await screen.findByText(/api\.calls:/);

    fireEvent.click(screen.getByRole("button", { name: "Edit rules" }));
    fireEvent.change(screen.getByLabelText("Minimum quantity"), {
      target: { value: "5" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save plan rules" }));

    const patch = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/plans/plan-1") && init?.method === "PATCH",
    );
    const body = JSON.parse(String((patch?.[1] as RequestInit).body));
    expect(body.minimum_quantity).toBe(5);
    expect(body.auto_close_on_end).toBe(false);
    // Empty date inputs clear the window explicitly (null alone means
    // "leave unchanged" for a PATCH).
    expect(body.clear_valid_from).toBe(true);
    expect(body.clear_valid_to).toBe(true);
  });
});
