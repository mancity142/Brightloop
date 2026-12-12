import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import type { Invoice } from "../../api/types";
import { AdminInvoices } from "./AdminInvoices";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const INVOICE: Invoice = {
  id: "inv-1",
  number: "INV-000001",
  subscription_id: "sub-1",
  customer_id: "customer-1",
  currency: "INR",
  period_start: "2026-12-01T00:00:00+00:00",
  period_end: "2027-01-01T00:00:00+00:00",
  subtotal_minor: 125000,
  discount_minor: 0,
  tax_minor: 22500,
  total_minor: 147500,
  amount_paid_minor: 0,
  status: "open",
  kind: "subscription",
  issued_at: "2026-12-01T00:00:00+00:00",
  due_date: "2026-12-15T00:00:00+00:00",
  paid_at: null,
  voided_at: null,
  sent_at: null,
  line_items: [
    {
      id: "line-1",
      description: "Suite seats",
      quantity: 1,
      unit_amount_minor: 125000,
      amount_minor: 125000,
      metric_key: null,
      variant_label: "Odoo",
      variant_price_adjustment_minor: 25000,
      seats_per_unit: 1,
      seats_total: 1,
    },
  ],
};

function stubApi() {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/invoices?")) return jsonResponse([INVOICE]);
    if (url.endsWith("/invoices/inv-1/send")) {
      return jsonResponse({ ...INVOICE, sent_at: "2026-12-02T00:00:00+00:00" });
    }
    if (url.endsWith("/invoices/inv-1/payments") && init?.method === "POST") {
      return jsonResponse(
        {
          id: "payment-1",
          invoice_id: "inv-1",
          customer_id: "customer-1",
          gateway: "manual",
          gateway_payment_id: null,
          amount_minor: 500,
          currency: "INR",
          status: "succeeded",
          note: null,
          payment_method: "cash",
          payment_date: "2026-01-15T12:00:00+00:00",
          created_at: "2026-12-02T00:00:00+00:00",
          succeeded_at: "2026-12-02T00:00:00+00:00",
        },
        201,
      );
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

describe("AdminInvoices Sprint 2 operations", () => {
  it("shows frozen line items and sends an invoice", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminInvoices />);

    expect(await screen.findByText("INV-000001")).toBeTruthy();
    expect(screen.getByText(/Suite seats/)).toBeTruthy();
    expect(screen.getByText(/\(Odoo\)/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    const post = await findCall(fetchMock, (url) =>
      url.endsWith("/invoices/inv-1/send"),
    );
    expect((post?.[1] as RequestInit).method).toBe("POST");
  });

  it("records a manual payment with method and backdated date", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminInvoices />);
    await screen.findByText("INV-000001");

    fireEvent.change(screen.getByPlaceholderText("Amount (minor)"), {
      target: { value: "500" },
    });
    fireEvent.change(screen.getByLabelText("Payment method for INV-000001"), {
      target: { value: "cash" },
    });
    fireEvent.change(screen.getByLabelText("Payment date for INV-000001"), {
      target: { value: "2026-01-15" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Record payment" }));

    const post = await findCall(
      fetchMock,
      (url, init) =>
        url.endsWith("/invoices/inv-1/payments") && init?.method === "POST",
    );
    expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({
      amount_minor: 500,
      note: null,
      payment_method: "cash",
      payment_date: "2026-01-15T12:00:00.000Z",
    });
  });

  it("filters the list by status", async () => {
    const fetchMock = stubApi();
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminInvoices />);
    await screen.findByText("INV-000001");

    fireEvent.change(screen.getByLabelText("Status"), {
      target: { value: "paid" },
    });

    await findCall(fetchMock, (url) => url.includes("invoice_status=paid"));
  });
});
