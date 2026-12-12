import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import type {
  Plan,
  Price,
  Product,
  ProductVariant,
  Quote,
  QuoteTemplate,
} from "../../api/types";
import { AdminQuotes } from "./AdminQuotes";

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
  unit_amount_minor: 100000,
  is_archived: false,
};

const VARIANT: ProductVariant = {
  id: "variant-1",
  product_id: "product-1",
  name: "Odoo",
  attribute_name: null,
  attribute_value: null,
  price_adjustment_minor: 2500,
  seats_per_unit: 1,
  track_inventory: false,
  stock_on_hand: 0,
  is_active: true,
};

const QUOTE: Quote = {
  id: "quote-1",
  number: "QT-000001",
  customer_id: "customer-1",
  created_by_id: "staff-1",
  template_id: "template-1",
  plan_id: "plan-1",
  price_id: "price-1",
  discount_id: null,
  tax_rate_id: null,
  quantity: 1,
  variant_id: null,
  variant_label: "Odoo",
  variant_price_adjustment_minor: 2500,
  seats_per_unit: 1,
  seats_total: 1,
  payment_terms_days: 15,
  status: "draft",
  currency: "INR",
  unit_amount_minor: 102500,
  subtotal_minor: 102500,
  discount_minor: 0,
  tax_minor: 0,
  total_minor: 102500,
  notes: null,
  expires_at: "2027-01-08T00:00:00+00:00",
  accepted_at: null,
  created_at: "2026-12-09T00:00:00+00:00",
  line_items: [
    {
      id: "line-1",
      product_id: "product-1",
      variant_id: null,
      description: "Suite seats",
      quantity: 1,
      unit_amount_minor: 102500,
      tax_rate_id: null,
      tax_basis_points: 0,
      line_subtotal_minor: 102500,
      discount_minor: 0,
      tax_minor: 0,
      line_total_minor: 102500,
      variant_label: "Odoo",
      variant_price_adjustment_minor: 2500,
      seats_per_unit: 1,
      seats_total: 1,
      position: 0,
    },
  ],
};

const TEMPLATE: QuoteTemplate = {
  id: "template-1",
  name: "Standard renewal",
  description: null,
  default_plan_id: "plan-1",
  default_validity_days: 30,
  default_payment_terms_days: 15,
  is_active: true,
  created_at: "2026-12-01T00:00:00+00:00",
  updated_at: "2026-12-01T00:00:00+00:00",
  line_items: [
    {
      id: "template-line-1",
      product_id: "product-1",
      variant_id: null,
      description: "Suite seats",
      quantity: 1,
      unit_amount_minor: 100000,
      tax_rate_id: null,
      position: 0,
    },
  ],
};

function stubApi() {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/products?")) return jsonResponse([PRODUCT]);
    if (url.endsWith("/products/product-1/plans")) return jsonResponse([PLAN]);
    if (url.endsWith("/products/product-1/variants")) return jsonResponse([VARIANT]);
    if (url.endsWith("/plans/plan-1/prices")) return jsonResponse([PRICE]);
    if (url.endsWith("/quotes/templates")) {
      if (init?.method === "POST") {
        return jsonResponse({ ...TEMPLATE, id: "template-2" }, 201);
      }
      return jsonResponse([TEMPLATE]);
    }
    if (url.endsWith("/quotes") || url.includes("/quotes?")) {
      if (init?.method === "POST") {
        return jsonResponse({ ...QUOTE, id: "quote-2" }, 201);
      }
      return jsonResponse([QUOTE]);
    }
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

describe("AdminQuotes Sprint 2 workflow", () => {
  it("lists quotes with numbers, line items and templates", async () => {
    vi.stubGlobal("fetch", stubApi());
    render(<AdminQuotes />);

    expect(await screen.findByText("QT-000001")).toBeTruthy();
    expect(screen.getAllByText(/Suite seats/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Standard renewal").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Odoo").length).toBeGreaterThan(0);
    expect(screen.getAllByText("15 days").length).toBeGreaterThan(0);
  });

  it("creates a quote for a customer", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminQuotes />);
    await screen.findByText("QT-000001");

    fireEvent.change(screen.getByLabelText("Customer ID"), {
      target: { value: "customer-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create quote" }));

    const post = await findCall(
      fetchMock,
      (url, init) => url.endsWith("/quotes") && init?.method === "POST",
    );
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body.customer_id).toBe("customer-1");
    expect(body.plan_id).toBe("plan-1");
    expect(body.price_id).toBe("price-1");
  });

  it("creates a quote template with a line item", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminQuotes />);
    await screen.findByText("QT-000001");

    fireEvent.change(screen.getByLabelText("Template name"), {
      target: { value: "Annual renewal" },
    });
    fireEvent.change(screen.getByLabelText("Line description"), {
      target: { value: "Suite seats" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create template" }));

    const post = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/quotes/templates") && init?.method === "POST",
    );
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body.name).toBe("Annual renewal");
    expect(body.default_plan_id).toBe("plan-1");
    expect(body.line_items).toHaveLength(1);
    expect(body.line_items[0].product_id).toBe("product-1");
  });

  it("sends the selected product variant with the quote", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminQuotes />);
    await screen.findByText("QT-000001");

    fireEvent.change(screen.getByLabelText("Customer ID"), {
      target: { value: "customer-1" },
    });
    fireEvent.change(screen.getByLabelText("Variant (optional)"), {
      target: { value: "variant-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create quote" }));

    const post = await findCall(
      fetchMock,
      (url, init) => url.endsWith("/quotes") && init?.method === "POST",
    );
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body.variant_id).toBe("variant-1");
  });

  it("prefills plan validity, terms and lines from a template", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminQuotes />);
    await screen.findByText("QT-000001");

    fireEvent.change(screen.getByLabelText("Customer ID"), {
      target: { value: "customer-1" },
    });
    fireEvent.change(screen.getByLabelText("Expires in (days)"), {
      target: { value: "7" },
    });
    fireEvent.change(screen.getByLabelText("Template (optional)"), {
      target: { value: "template-1" },
    });

    expect(
      (screen.getByLabelText("Expires in (days)") as HTMLInputElement).value,
    ).toBe("30");
    expect(
      (screen.getByLabelText("Payment terms (days)") as HTMLInputElement).value,
    ).toBe("15");

    fireEvent.click(screen.getByRole("button", { name: "Create quote" }));

    const post = await findCall(
      fetchMock,
      (url, init) => url.endsWith("/quotes") && init?.method === "POST",
    );
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body.template_id).toBe("template-1");
    expect(body.expires_in_days).toBe(30);
    expect(body.payment_terms_days).toBe(15);
    expect(body.line_items).toHaveLength(1);
    expect(body.line_items[0].unit_amount_minor).toBe(100000);
  });

  it("adds arbitrary line items to a quote", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminQuotes />);
    await screen.findByText("QT-000001");

    fireEvent.change(screen.getByLabelText("Customer ID"), {
      target: { value: "customer-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add line item" }));
    fireEvent.change(screen.getByLabelText("Product"), {
      target: { value: "product-1" },
    });
    fireEvent.change(screen.getByLabelText("Unit amount (minor, optional)"), {
      target: { value: "12345" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create quote" }));

    const post = await findCall(
      fetchMock,
      (url, init) => url.endsWith("/quotes") && init?.method === "POST",
    );
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body.line_items).toHaveLength(1);
    expect(body.line_items[0].product_id).toBe("product-1");
    expect(body.line_items[0].unit_amount_minor).toBe(12345);
  });
});
