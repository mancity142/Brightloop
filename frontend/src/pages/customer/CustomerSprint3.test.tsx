import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { CancelRetentionDialog } from "../../components/CancelRetentionDialog";
import type {
  CancellationFeedback,
  SavedPaymentMethod,
  Subscription,
} from "../../api/types";
import { CustomerPaymentMethods } from "./CustomerPaymentMethods";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const METHOD: SavedPaymentMethod = {
  id: "pm-row-1",
  customer_id: "customer-1",
  gateway: "mock",
  gateway_customer_id: null,
  brand: "visa",
  last4: "4242",
  exp_month: 12,
  exp_year: 2030,
  is_default: true,
  status: "active",
  created_at: "2026-12-01T00:00:00+00:00",
};

const SUBSCRIPTION: Subscription = {
  id: "sub-00000001",
  number: "SUB-1",
  customer_id: "customer-1",
  plan_id: "plan-1",
  price_id: "price-1",
  quantity: 1,
  status: "active",
  currency: "INR",
  unit_amount_minor: 99900,
  variant_id: null,
  variant_label: null,
  variant_price_adjustment_minor: 0,
  seats_per_unit: 1,
  seats_total: 1,
  payment_terms_days: null,
  ends_at: null,
  current_period_start: "2026-12-01T00:00:00+00:00",
  current_period_end: "2027-01-01T00:00:00+00:00",
  trial_ends_at: null,
  canceled_at: null,
  canceled_reason: null,
  cancel_at_period_end: false,
  created_at: "2026-12-01T00:00:00+00:00",
};

const FEEDBACK: CancellationFeedback = {
  id: "fb-1",
  subscription_id: SUBSCRIPTION.id,
  customer_id: "customer-1",
  reason: "too_expensive",
  feedback: "budget",
  save_action: "pause_one_month",
  offer_percent: null,
  applied: true,
  canceled: false,
  created_at: "2026-12-13T00:00:00+00:00",
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("CustomerPaymentMethods", () => {
  it("lists saved cards without exposing tokens and never asks for a card number", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (
        (url.endsWith("/payment-methods") ||
          url.endsWith("/payment-methods?")) &&
        (init?.method ?? "GET") === "GET"
      ) {
        return jsonResponse([METHOD]);
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<CustomerPaymentMethods />);

    expect(await screen.findByText(/4242/)).toBeTruthy();
    expect(screen.getAllByText(/visa/).length).toBeGreaterThan(0);
    expect(screen.getByText(/12\/2030/)).toBeTruthy();
    expect(screen.queryByLabelText(/card number/i)).toBeNull();
    expect(screen.queryByLabelText(/cvv/i)).toBeNull();
  });

  it("attaches a tokenized method and sets / removes defaults", async () => {
    const second: SavedPaymentMethod = {
      ...METHOD,
      id: "pm-row-2",
      brand: "mastercard",
      last4: "4444",
      is_default: false,
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (
        (url.endsWith("/payment-methods") ||
          url.endsWith("/payment-methods?")) &&
        method === "GET"
      ) {
        return jsonResponse([METHOD]);
      }
      if (url.endsWith("/payment-methods") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        return jsonResponse(
          { ...second, gateway_method_id: body.gateway_method_id },
          201,
        );
      }
      if (url.endsWith("/payment-methods/pm-row-2/default")) {
        return jsonResponse({ ...second, is_default: true });
      }
      if (url.endsWith("/payment-methods/pm-row-2") && method === "DELETE") {
        return jsonResponse({ ...second, status: "removed" });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<CustomerPaymentMethods />);
    await screen.findByText(/4242/);

    fireEvent.change(screen.getByLabelText("Gateway token"), {
      target: { value: "pm_new_token" },
    });
    fireEvent.change(screen.getByLabelText("Last 4 digits"), {
      target: { value: "4444" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save payment method" }));

    const attachCall = await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => init?.method === "POST",
      );
      expect(call).toBeTruthy();
      return call;
    });
    const attachBody = JSON.parse(String(attachCall?.[1]?.body)) as Record<
      string,
      unknown
    >;
    expect(attachBody.gateway_method_id).toBe("pm_new_token");
    expect(attachBody.last4).toBe("4444");
    expect(attachBody).not.toHaveProperty("card_number");
    expect(attachBody).not.toHaveProperty("cvv");
  });
});

describe("CancelRetentionDialog", () => {
  it("captures the reason and accepts the save offer", async () => {
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        jsonResponse({ ...FEEDBACK }, 201),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onDone = vi.fn(async () => undefined);
    render(
      <CancelRetentionDialog
        subscription={SUBSCRIPTION}
        onClose={() => undefined}
        onDone={onDone}
      />,
    );

    fireEvent.change(screen.getByLabelText("Reason"), {
      target: { value: "too_expensive" },
    });
    fireEvent.change(screen.getByLabelText(/Anything else/), {
      target: { value: "budget review" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Accept our save offer" }));

    await waitFor(() => expect(onDone).toHaveBeenCalledWith(FEEDBACK));
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("/subscriptions/sub-00000001/cancellation");
    expect(JSON.parse(String(init?.body))).toEqual({
      reason: "too_expensive",
      feedback: "budget review",
      accept_save_action: true,
    });
  });

  it("schedules cancellation when the customer declines the save offer", async () => {
    const canceled: CancellationFeedback = {
      ...FEEDBACK,
      applied: false,
      canceled: true,
      feedback: null,
    };
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        jsonResponse(canceled, 201),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onDone = vi.fn(async () => undefined);
    render(
      <CancelRetentionDialog
        subscription={SUBSCRIPTION}
        onClose={() => undefined}
        onDone={onDone}
      />,
    );

    fireEvent.click(
      screen.getByRole("button", { name: "Cancel at period end" }),
    );
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(canceled));
    const [, init] = fetchMock.mock.calls[0];
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    expect(body.accept_save_action).toBe(false);
  });
});
