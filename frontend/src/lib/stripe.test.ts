import { afterEach, describe, expect, it, vi } from "vitest";

import { createStripeClient, loadStripeJs } from "./stripe";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.head
    .querySelectorAll('script[src="https://js.stripe.com/v3"]')
    .forEach((node) => node.remove());
});

describe("Stripe.js loader", () => {
  it("injects the Stripe.js script once and resolves when it loads", async () => {
    const pending = loadStripeJs();
    const scripts = document.head.querySelectorAll(
      'script[src="https://js.stripe.com/v3"]',
    );
    expect(scripts).toHaveLength(1);
    // A second call reuses the same in-flight promise and adds no script.
    const again = loadStripeJs();
    expect(again).toBe(pending);
    expect(
      document.head.querySelectorAll('script[src="https://js.stripe.com/v3"]'),
    ).toHaveLength(1);

    vi.stubGlobal("Stripe", vi.fn());
    scripts[0].dispatchEvent(new Event("load"));
    await expect(pending).resolves.toBeUndefined();
  });

  it("rejects and cleans up when the script fails to load", async () => {
    const pending = loadStripeJs();
    const script = document.head.querySelector(
      'script[src="https://js.stripe.com/v3"]',
    );
    expect(script).not.toBeNull();
    script?.dispatchEvent(new Event("error"));
    await expect(pending).rejects.toThrow("Could not load Stripe.js.");
    expect(
      document.head.querySelector('script[src="https://js.stripe.com/v3"]'),
    ).toBeNull();
  });

  it("does nothing when Stripe.js is already present", async () => {
    vi.stubGlobal("Stripe", vi.fn());
    await loadStripeJs();
    expect(
      document.head.querySelector('script[src="https://js.stripe.com/v3"]'),
    ).toBeNull();
  });

  it("initializes Stripe with the publishable key", async () => {
    const client = { elements: vi.fn(), createPaymentMethod: vi.fn() };
    const factory = vi.fn(() => client);
    vi.stubGlobal("Stripe", factory);
    await expect(createStripeClient("pk_test_demo")).resolves.toBe(client);
    expect(factory).toHaveBeenCalledWith("pk_test_demo");
  });
});
