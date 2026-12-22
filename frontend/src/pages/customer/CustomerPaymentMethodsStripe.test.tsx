import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import type { PaymentMethodConfig, SavedPaymentMethod } from "../../api/types";
import { CustomerPaymentMethods } from "./CustomerPaymentMethods";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAVED: SavedPaymentMethod = {
  id: "pm-row-stripe",
  customer_id: "customer-1",
  gateway: "stripe",
  gateway_customer_id: null,
  brand: "visa",
  last4: "4242",
  exp_month: 12,
  exp_year: 2030,
  is_default: true,
  status: "active",
  created_at: "2026-12-22T00:00:00+00:00",
};

const ENABLED: PaymentMethodConfig = {
  stripe_elements_enabled: true,
  stripe_publishable_key: "pk_test_elements_demo",
  token_attach_enabled: true,
};

const DISABLED: PaymentMethodConfig = {
  stripe_elements_enabled: false,
  stripe_publishable_key: null,
  token_attach_enabled: true,
};

function stripeMock(createPaymentMethod: ReturnType<typeof vi.fn>) {
  const card = {
    mount: vi.fn(),
    destroy: vi.fn(),
    clear: vi.fn(),
  };
  const create = vi.fn(() => card);
  const elements = vi.fn(() => ({ create }));
  const factory = vi.fn(() => ({ elements, createPaymentMethod }));
  return { card, create, elements, factory };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.head
    .querySelectorAll('script[src="https://js.stripe.com/v3"]')
    .forEach((node) => node.remove());
});

describe("CustomerPaymentMethods Stripe Elements", () => {
  it("mounts Stripe's Card Element when enabled and attaches only the returned token", async () => {
    const createPaymentMethod = vi.fn(async () => ({
      paymentMethod: {
        id: "pm_card_visa",
        card: { brand: "visa", last4: "4242", exp_month: 12, exp_year: 2030 },
      },
    }));
    const stripe = stripeMock(createPaymentMethod);
    vi.stubGlobal("Stripe", stripe.factory);

    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.endsWith("/payment-methods/config") && method === "GET") {
          return jsonResponse(ENABLED);
        }
        if (
          (url.endsWith("/payment-methods") ||
            url.endsWith("/payment-methods?")) &&
          method === "GET"
        ) {
          return jsonResponse([]);
        }
        if (url.endsWith("/payment-methods") && method === "POST") {
          const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
          expect(body.gateway_method_id).toBe("pm_card_visa");
          return jsonResponse(SAVED, 201);
        }
        return jsonResponse({}, 404);
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<CustomerPaymentMethods />);

    const save = await screen.findByRole("button", {
      name: "Save card securely",
    });
    await waitFor(() => expect(stripe.card.mount).toHaveBeenCalled());
    expect(stripe.factory).toHaveBeenCalledWith("pk_test_elements_demo");
    expect(stripe.elements).toHaveBeenCalled();
    expect(stripe.create).toHaveBeenCalledWith("card");
    const host = document.getElementById("pm-stripe-card");
    expect(host).not.toBeNull();
    expect(stripe.card.mount).toHaveBeenCalledWith(host);
    expect(save.hasAttribute("disabled")).toBe(false);

    // The portal never builds its own card-number or CVV inputs: card data
    // lives inside Stripe's Element only.
    expect(screen.queryByLabelText(/card number/i)).toBeNull();
    expect(screen.queryByLabelText(/cvv/i)).toBeNull();

    fireEvent.click(save);

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([, init]) =>
            init?.method === "POST" &&
            String((init as RequestInit & { body?: BodyInit }).body).includes(
              "pm_card_visa",
            ),
        ),
      ).toBe(true),
    );
    const attachCall = fetchMock.mock.calls.find(
      ([, init]) => init?.method === "POST",
    );
    const body = JSON.parse(String(attachCall?.[1]?.body)) as Record<
      string,
      unknown
    >;
    expect(body).toEqual({
      gateway: "stripe",
      gateway_method_id: "pm_card_visa",
      brand: "visa",
      last4: "4242",
      exp_month: 12,
      exp_year: 2030,
      make_default: true,
    });
    expect(createPaymentMethod).toHaveBeenCalledWith({
      type: "card",
      card: stripe.card,
    });
    expect(stripe.card.clear).toHaveBeenCalled();
    // The token-paste form stays available as a fallback.
    expect(screen.getByLabelText("Gateway token")).toBeTruthy();
  });

  it("shows Stripe's verification error and posts nothing when card creation fails", async () => {
    const createPaymentMethod = vi.fn(async () => ({
      error: { message: "Your card was declined." },
    }));
    const stripe = stripeMock(createPaymentMethod);
    vi.stubGlobal("Stripe", stripe.factory);

    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.endsWith("/payment-methods/config") && method === "GET") {
          return jsonResponse(ENABLED);
        }
        if (
          (url.endsWith("/payment-methods") ||
            url.endsWith("/payment-methods?")) &&
          method === "GET"
        ) {
          return jsonResponse([]);
        }
        return jsonResponse({}, 404);
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<CustomerPaymentMethods />);
    const save = await screen.findByRole("button", {
      name: "Save card securely",
    });
    await waitFor(() => expect(stripe.card.mount).toHaveBeenCalled());
    fireEvent.click(save);

    expect(await screen.findByText("Your card was declined.")).toBeTruthy();
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === "POST"),
    ).toBe(false);
  });

  it("keeps the token-paste form and never loads Stripe.js when disabled", async () => {
    const factory = vi.fn();
    vi.stubGlobal("Stripe", factory);
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.endsWith("/payment-methods/config") && method === "GET") {
          return jsonResponse(DISABLED);
        }
        if (
          (url.endsWith("/payment-methods") ||
            url.endsWith("/payment-methods?")) &&
          method === "GET"
        ) {
          return jsonResponse([]);
        }
        return jsonResponse({}, 404);
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<CustomerPaymentMethods />);
    expect(await screen.findByLabelText("Gateway token")).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Save card securely" }),
    ).toBeNull();
    expect(factory).not.toHaveBeenCalled();
  });

  it("falls back to the token form when Stripe.js fails to initialize", async () => {
    const factory = vi.fn(() => {
      throw new Error("script blocked");
    });
    vi.stubGlobal("Stripe", factory);
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.endsWith("/payment-methods/config") && method === "GET") {
          return jsonResponse(ENABLED);
        }
        if (
          (url.endsWith("/payment-methods") ||
            url.endsWith("/payment-methods?")) &&
          method === "GET"
        ) {
          return jsonResponse([]);
        }
        return jsonResponse({}, 404);
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<CustomerPaymentMethods />);
    expect(
      await screen.findByText(/Secure card entry is unavailable/),
    ).toBeTruthy();
    const save = screen.getByRole("button", { name: "Save card securely" });
    expect(save.hasAttribute("disabled")).toBe(true);
    // Token form stays usable.
    fireEvent.change(screen.getByLabelText("Gateway token"), {
      target: { value: "pm_fallback_token" },
    });
    expect(
      screen
        .getByRole("button", { name: "Save payment method" })
        .hasAttribute("disabled"),
    ).toBe(false);
  });
});
